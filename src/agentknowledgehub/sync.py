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
import shutil
import subprocess
import sys
from pathlib import Path

from . import share as share_mod
from .share import MANIFEST, SHARE_MANIFEST, _git, _is_url, repos_dir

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
def _pull_folder(root: Path, prefix: str) -> Path:
    return repos_dir(root) / f"{prefix.strip('-_') or 'shared'}-pull"


def _head(folder: Path) -> str:
    return _git(folder, "rev-parse", "HEAD").stdout.strip()


def _grant(root: Path, names: list[str], readers: list[str]):
    """Let readers read the new wikis: an acl.json entry only for names that have none."""
    if not names or not readers:
        return
    p = _idx(root) / "acl.json"
    try:
        acl = json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        raise SystemExit(f"{p} is not valid JSON: fix it, then run sync again") from None
    if not isinstance(acl, dict):
        raise SystemExit(f"{p} is not a JSON object: fix it, then run sync again")
    added = [n for n in names if n not in acl]
    for n in added:
        acl[n] = {"read": list(readers)}
    if added:
        _write_json(p, acl)


def pull(root: Path, source: str, prefix: str, readers: list[str] | None = None, index: bool = True) -> dict:
    """Fetch a shared repo (made by share_all) and update the wikis that changed as <prefix><wiki>."""
    from .server import check_agent
    from .share import import_wiki
    root = Path(root).expanduser()
    folder = _pull_folder(root, prefix)
    old = ""
    if (folder / ".git").exists():
        old = _head(folder)
        _git(folder, "fetch", "-q", "--depth", "1", "origin")
        _git(folder, "reset", "-q", "--hard", "FETCH_HEAD")
    else:
        folder.parent.mkdir(parents=True, exist_ok=True)
        src = source if _is_url(source) else str(Path(source).expanduser().resolve())
        r = subprocess.run(["git", "clone", "-q", "--depth", "1", "--", src, str(folder)], capture_output=True, text=True)
        if r.returncode:
            raise SystemExit(f"git clone failed: {r.stderr.strip()}")
    new = _head(folder)
    try:
        agents = json.loads((folder / SHARE_MANIFEST).read_text())["agents"]
        assert isinstance(agents, list) and all(isinstance(a, str) for a in agents)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise SystemExit(f"{source} is not a shared repo of all wikis (no readable {SHARE_MANIFEST})") from None

    state = load_state(root).get("pull", {})
    if old and old != new:
        diff = _git(folder, "diff", "--name-only", old, new, check=False)
        changed = {p.split("/")[1] for p in diff.stdout.split() if p.startswith("wikis/") and p.count("/") >= 2} \
            if diff.returncode == 0 else set(agents)       # shallow history lost the old commit: redo all
    elif old and state.get("head") == new:
        changed = set()
    else:
        changed = set(agents)

    updated, created, skipped, retry = [], [], [], False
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
        if dest.is_symlink() or (dest.exists() and not (dest / MANIFEST).is_file()):
            skipped.append(f"{name}: a wiki of this name already exists here and was not made by sync")
            continue
        if (dest / MANIFEST).is_file():
            try:
                came_from = json.loads((dest / MANIFEST).read_text()).get("agent")
            except (OSError, ValueError, AttributeError):
                came_from = None
            if came_from != a:
                skipped.append(f"{name}: already imported from another wiki ({came_from!r})")
                continue
        was_there = dest.exists()
        try:
            import_wiki(root, name, str(folder / "wikis" / a), replace=True)
        except SystemExit as e:
            skipped.append(f"{name}: {e}")
            retry = True                            # not recorded as done: the next run tries again
            continue
        (updated if was_there else created).append(name)
    _grant(root, created, readers or [])
    if index:
        from .fleet import FleetMemory
        for name in updated + created:
            FleetMemory(root, name).index(name).build(background=False)
    if not retry:
        st = load_state(root)
        st["pull"] = {"head": new}
        _write_json(_idx(root) / "sync-state.json", st)
    gone = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name.startswith(prefix)
                  and (p / MANIFEST).is_file() and p.name[len(prefix):] not in agents) if prefix else []
    return {"head": new, "created": created, "updated": updated, "skipped": skipped, "gone_upstream": gone}


# ---------- one tick ----------
def run(root: Path, index: bool = True) -> dict:
    """What the timer calls: push and/or pull as set in sync.json. Errors are recorded, never raised."""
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
            for job, fn in (("backup", lambda: share_mod.backup(root, repo=p.get("backup_repo"))),
                            ("share", lambda: share_mod.share_all(root, repo=p.get("share_repo")))):
                try:
                    r = fn()
                    out[job] = {"remote": r["remote"], "committed": r["committed"]}
                except SystemExit as e:
                    out["errors"].append(f"{job}: {e}")
        if isinstance(s.get("pull"), dict):
            p = s["pull"]
            try:
                out["pull"] = pull(root, p["from"], p.get("prefix", ""), p.get("readable_by"), index=index)
            except (SystemExit, KeyError) as e:
                out["errors"].append(f"pull: {e}")
        state = load_state(root)
        state["last_run"] = out
        if not out["errors"]:
            state["last_ok"] = out["time"]
        _write_json(_idx(root) / "sync-state.json", state)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return out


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
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if p.exists():
        p.unlink()
        return True
    return False
