"""Keep memory in sync through GitHub on a timer.

Push (your machine): every tick backs up the whole memory to its private repo (`backup`) and pushes all your own
wikis without private pages to one shared repo (`share_all`, default knowledge-share).
Pull (someone else's machine): every tick fetches that shared repo and updates read-only copies named
<prefix><wiki>, e.g. jose-research. It never touches a wiki it did not create and never deletes one.

Settings: <root>/.index/sync.json. Last run: <root>/.index/sync-state.json; output: <root>/.index/sync.log.
The timer is a macOS launchd job (~/Library/LaunchAgents/com.agentknowledgehub.sync.plist).
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import share as share_mod
from .share import SHARE_MANIFEST, SYNC_MARK, _git, _is_url, repos_dir

LABEL = "com.agentknowledgehub.sync"
EVERY = re.compile(r"(\d+)([mhd])")
UNIT = {"m": 60, "h": 3600, "d": 86400}
MIN_SECONDS = 300


def parse_every(s: str) -> int:
    """'15m', '1h', '2h', '1d' -> seconds (5 minutes at least)."""
    m = EVERY.fullmatch(s.strip().lower())
    if not m or int(m.group(1)) * UNIT[m.group(2)] < MIN_SECONDS:
        raise SystemExit(f"bad interval {s!r}: use minutes, hours or days such as 15m, 1h, 2h or 1d (5m at least)")
    return int(m.group(1)) * UNIT[m.group(2)]


def _idx(root: Path) -> Path:
    return Path(root).expanduser() / ".index"


def load_settings(root: Path) -> dict:
    try:
        d = json.loads((_idx(root) / "sync.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(p: Path, d: dict):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1) + "\n")
    tmp.replace(p)


def save_settings(root: Path, d: dict):
    _write_json(_idx(root) / "sync.json", d)


def load_state(root: Path) -> dict:
    try:
        d = json.loads((_idx(root) / "sync-state.json").read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ---------- pull ----------
MARK = SYNC_MARK                                    # in each copy sync made: the repo it came from


def _pull_folder(root: Path, prefix: str) -> Path:
    return repos_dir(root) / f"pull-{prefix}"


def _head(folder: Path) -> str:
    return _git(folder, "rev-parse", "HEAD").stdout.strip()


def _read_acl(root: Path) -> dict:
    p = _idx(root) / "acl.json"
    try:
        acl = json.loads(p.read_text()) if p.exists() else {}
    except (OSError, ValueError):
        acl = None
    if not isinstance(acl, dict):
        raise SystemExit(f"{p} is not a valid JSON object: fix it, then run sync again (nothing was pulled)")
    return acl


def _made_by_sync(dest: Path, source: str) -> bool:
    try:
        return (dest / MARK).read_text().strip() == source
    except OSError:
        return False


def pull(root: Path, source: str, prefix: str, readers: list[str] | None = None, index: bool = True) -> dict:
    """Fetch a shared repo (made by share_all) and update the wikis that changed as <prefix><wiki>. Only copies
    this sync made from this source are ever replaced; a new copy gets an acl.json read entry if it has none."""
    from .server import check_agent
    from .share import import_wiki
    root = Path(root).expanduser()
    src = source if _is_url(source) else str(Path(source).expanduser().resolve())
    acl = _read_acl(root)                           # checked before anything changes
    folder = _pull_folder(root, prefix)
    if (folder / ".git").exists() and _git(folder, "remote", "get-url", "origin", check=False).stdout.strip() != src:
        shutil.rmtree(folder)                       # another repo now: start again from a fresh clone
    if (folder / ".git").exists():
        _git(folder, "fetch", "-q", "--depth", "1", "origin")
        _git(folder, "reset", "-q", "--hard", "FETCH_HEAD")
    else:
        folder.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["git", "clone", "-q", "--depth", "1", "--", src, str(folder)], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(f"git clone failed: {r.stderr.strip()}")
    new = _head(folder)
    try:
        agents = json.loads((folder / SHARE_MANIFEST).read_text())["agents"]
        assert isinstance(agents, list) and all(isinstance(a, str) for a in agents)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise SystemExit(f"{source} is not a shared repo of all wikis (no readable {SHARE_MANIFEST})") from None

    done = (load_state(root).get("pulls") or {}).get(prefix) or {}
    last = done.get("head") if done.get("from") == src else None   # the last commit fully brought in
    if last == new:
        changed = set()
    elif last:
        diff = _git(folder, "diff", "--name-only", last, new, check=False)
        changed = {p.split("/")[1] for p in diff.stdout.split() if p.startswith("wikis/") and p.count("/") >= 2} \
            if diff.returncode == 0 else set(agents)       # that commit is gone from the shallow clone: redo all
    else:
        changed = set(agents)
    changed |= set(done.get("retry") or []) if last else set()      # copies that failed last time

    updated, created, skipped, failed = [], [], [], []
    for a in agents:
        name = prefix + a
        dest = root / name
        if a not in changed and dest.is_dir():
            continue
        try:
            check_agent(name)
        except Exception as e:                      # a name this machine can't use
            skipped.append(f"{name}: {e}")
            continue
        if dest.is_symlink() or (dest.exists() and not _made_by_sync(dest, src)):
            skipped.append(f"{name}: a wiki of this name already exists here and was not made by this sync")
            continue
        was_there = dest.exists()
        try:
            import_wiki(root, name, str(folder / "wikis" / a), replace=True)
        except (SystemExit, Exception) as e:        # e.g. disk full: the next run tries this copy again
            if dest.is_dir() and not dest.is_symlink():
                (dest / MARK).write_text(src + "\n")   # failed after the swap: still this sync's copy
            failed.append((a, f"{name}: {e}"))
            continue
        (dest / MARK).write_text(src + "\n")
        (updated if was_there else created).append(name)
    added = [n for n in created if n not in acl] if readers else []
    if added:
        acl = _read_acl(root)
        for n in added:
            acl.setdefault(n, {"read": list(readers)})
        _write_json(_idx(root) / "acl.json", acl)
    if index:
        from .fleet import FleetMemory
        for name in updated + created:
            try:
                FleetMemory(root, name).index(name).build(background=False)
            except Exception as e:                  # the pages are in; the next run tries again
                failed.append((name[len(prefix):], f"{name}: index: {e}"))
    st = load_state(root)
    st.setdefault("pulls", {})[prefix] = {"from": src, "head": new, "retry": [a for a, _ in failed]}
    _write_json(_idx(root) / "sync-state.json", st)
    gone = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name.startswith(prefix)
                  and _made_by_sync(p, src) and p.name[len(prefix):] not in agents)
    return {"head": new, "created": created, "updated": updated, "skipped": skipped,
            "failed": [m for _, m in failed], "gone_upstream": gone}


# ---------- one tick ----------
def pulls(s: dict) -> dict:
    """{prefix: {"from", "readable_by"}} from the settings (also the single "pull" of the first version)."""
    out = {k: v for k, v in (s.get("pulls") or {}).items() if isinstance(v, dict) and v.get("from")} \
        if isinstance(s.get("pulls"), dict) else {}
    old = s.get("pull")
    if isinstance(old, dict) and old.get("from") and old.get("prefix", "") not in out:
        out[old.get("prefix", "")] = old
    return out


def run(root: Path, index: bool = True) -> dict:
    """What the timer calls: push and/or every pull set in sync.json. Errors are recorded, never raised."""
    root = Path(root).expanduser()
    s = load_settings(root)
    _idx(root).mkdir(parents=True, exist_ok=True)
    lock = open(_idx(root) / "sync.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return {"skipped": "an earlier sync is still running"}
    out: dict = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "errors": []}
    try:
        if s.get("push"):
            p = s["push"] if isinstance(s["push"], dict) else {}
            jobs = ((("backup", lambda: share_mod.backup(root, repo=p.get("backup_repo"))),) if p.get("backup", True)
                    else ()) + (("share", lambda: share_mod.share_all(root, repo=p.get("share_repo"))),)
            for job, fn in jobs:
                try:
                    r = fn()
                    out[job] = {"remote": r["remote"], "committed": r["committed"]}
                except (SystemExit, Exception) as e:
                    out["errors"].append(f"{job}: {e}")
        for prefix, p in pulls(s).items():
            try:
                r = pull(root, p["from"], prefix, p.get("readable_by"), index=index)
                out.setdefault("pulls", {})[prefix] = r
                out["errors"] += [f"pull {prefix}: {m}" for m in r["failed"]]
            except (SystemExit, Exception) as e:
                out["errors"].append(f"pull {prefix}: {e}")
        state = load_state(root)
        state["last_run"] = out
        if not out["errors"]:
            state["last_ok"] = out["time"]
        _write_json(_idx(root) / "sync-state.json", state)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return out


# ---------- setting it up ----------
GITHUB_URL = re.compile(r"github\.com[:/]([A-Za-z0-9][A-Za-z0-9-]*)/")


def _reachable(url: str) -> bool:
    return subprocess.run(["git", "ls-remote", "-q", "--", url, "HEAD"], capture_output=True, text=True,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).returncode == 0


def resolve(who: str) -> tuple[str, str]:
    """A GitHub user name -> (that user's knowledge-share repo, '<user>-'), over SSH or else HTTPS, whichever this
    machine can read. A git URL or folder is kept; its prefix is the GitHub owner, or '' if there is none."""
    if share_mod.USER_NAME.fullmatch(who) and not Path(who).expanduser().exists():
        for url in (f"git@github.com:{who}/knowledge-share.git", f"https://github.com/{who}/knowledge-share.git"):
            if _reachable(url):
                return url, f"{who}-"
        raise SystemExit(f"can't read github.com/{who}/knowledge-share: ask {who} to run `agentknowledgehub share "
                         "--with <your GitHub name>`, accept the invite on github.com, and check that git can reach "
                         "GitHub (an SSH key, or `gh auth login` then `gh auth setup-git`)")
    m = GITHUB_URL.search(who)
    return who, (f"{m.group(1)}-" if m else "")


def setup(root: Path, every: str | None = None, push: bool = False, pull_from: tuple[str, str] | None = None,
          readers: list[str] | None = None, index: bool = True, timer: bool = True) -> dict:
    """Save the settings, sync once now, then (if that worked) set the timer. pull_from = (source, prefix)."""
    root = Path(root).expanduser()
    s = load_settings(root)
    before = json.loads(json.dumps(s))
    s["every"] = every or s.get("every") or "15m"
    seconds = parse_every(s["every"])
    if push:
        s["push"] = True if not isinstance(s.get("push"), dict) else {**s["push"], "backup": True}
    if pull_from:
        src, prefix = pull_from
        s.setdefault("pulls", {})[prefix] = {"from": src, "readable_by": readers or ["*"]}
        if isinstance(s.get("pull"), dict) and s["pull"].get("prefix", "") == prefix:
            del s["pull"]
    save_settings(root, s)
    r = run(root, index=index)
    if r.get("skipped"):
        save_settings(root, before)
        raise SystemExit(r["skipped"] + "; nothing was saved, try again in a minute")
    started = bool(pull_from) and pull_from[1] in (r.get("pulls") or {})    # some copies came in: keep it
    mine = [e for e in r.get("errors", []) if (pull_from and not started and e.startswith(f"pull {pull_from[1]}:"))
            or (push and e.split(":")[0] in ("backup", "share"))]
    if mine:                                        # what this command added is taken back
        save_settings(root, before)
        raise SystemExit("sync failed, so nothing was saved and no timer was set:\n  " + "\n  ".join(mine) +
                         "\nfix that and run the same command again")
    r["warnings"] = [e for e in r.get("errors", []) if e not in mine]
    r["timer"] = str(install_timer(root, seconds)) if timer and sys.platform == "darwin" else ""
    if timer and sys.platform != "darwin":
        r["cron"] = shlex.join(_command(root.resolve()))
    r["every"] = s["every"]
    return r


# ---------- the timer (macOS launchd) ----------
def _launchctl(*args: str) -> subprocess.CompletedProcess:
    """Run launchctl (one place, so tests can replace it)."""
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def plist_path() -> Path:
    d = os.environ.get("AGENTKNOWLEDGEHUB_LAUNCHAGENTS") or "~/Library/LaunchAgents"
    return Path(d).expanduser() / f"{LABEL}.plist"


def _command(root: Path) -> list[str]:
    """The same way the agents start the server (uvx from the repo), so the timer always runs the current version."""
    from .install import SERVER, SOURCE
    uvx = shutil.which("uvx")
    if uvx:
        return [uvx, "--quiet", "--from", SOURCE, SERVER, "sync", "--run", "--root", str(root)]
    return [sys.executable, "-m", "agentknowledgehub", "sync", "--run", "--root", str(root)]


def install_timer(root: Path, seconds: int) -> Path:
    if sys.platform != "darwin":
        raise SystemExit("the timer is set up on macOS only; elsewhere add a cron line that runs: "
                         + " ".join(_command(root)))
    root = Path(root).expanduser().resolve()
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    plist = {"Label": LABEL, "ProgramArguments": _command(root), "StartInterval": seconds, "RunAtLoad": False,
             "StandardOutPath": str(root / ".index" / "sync.log"),
             "StandardErrorPath": str(root / ".index" / "sync.log"),
             "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}}
    with p.open("wb") as f:
        plistlib.dump(plist, f)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")              # an older timer, if any
    r = _launchctl("bootstrap", domain, str(p))
    if r.returncode:
        raise SystemExit(f"could not start the timer: {(r.stderr or r.stdout).strip()}")
    return p


def remove_timer() -> bool:
    p = plist_path()
    if sys.platform == "darwin":
        _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if p.exists():
        p.unlink()
        return True
    return False
