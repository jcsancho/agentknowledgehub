"""Export one agent's wiki to a plain folder (e.g. a private git repo) and import such a folder as a wiki.

An export folder looks like a wiki and can be committed and pushed as is:
    agentknowledgehub-export.json   manifest (format, agent, date, counts)
    CLAUDE.md, index.md, log.md     wiki rules, table of contents, log
    wiki/**.md                      pages (always this layout, even for a vault without a wiki/ folder)
    raw/                            filed sources
    facts.jsonl                     dated facts, only with --all (one JSON object per line, sorted)

By default an export is meant for other people: private pages (wiki/private/, `private: true`) and superseded
rule pages are left out, and index.md / log.md lines that link to a left-out page are dropped. --all keeps
everything plus the facts, for a backup of your own memory. Search indexes, the answer cache, proposals, tokens,
acl.json and .persona/ never leave the machine.

Import copies an export folder (or clones a git URL first) into <root>/<agent> as its own wiki, loads its facts
under that agent and re-derives its rule rows. It never touches an existing wiki unless that wiki came from an
earlier import and --replace is given.
"""
from __future__ import annotations

import datetime
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .init import _check_name, ensure_root
from .vault import list_pages, pages_dir, raw_dir, special_file, vault_dir

MANIFEST = "agentknowledgehub-export.json"
FORMAT = 1
OWNED = ("wiki", "raw", "files", "CLAUDE.md", "index.md", "log.md", "facts.jsonl", "tables.jsonl", "SOUL.md",
         MANIFEST)  # what export writes
FIRST_EXPORT_OK = {"readme.md", "license"}      # a fresh GitHub repo may hold these; anything else is refused
SYNC_MARK = ".sync-from"                       # in a copy made by `sync`: the repo it came from
PERSONA_SOUL = ".persona-SOUL.md"              # an imported agent soul, until it is moved to .persona/
FACT_KEYS = ("key", "value", "as_of", "valid_to", "support", "evidence", "created")


def _copy_other_files(root: Path, agent: str, dst: Path, covered: set, raw: Path) -> int:
    """A backup keeps every other file of the wiki too (images, JSON, drawings, an index.md inside wiki/): under
    files/, at its path in the wiki/ layout, so import puts it back next to the pages it belongs with. The pages
    folder is followed even when it is a link (as list_pages does); other links are skipped."""
    vault, pages = vault_dir(root, agent), pages_dir(root, agent)
    trees = [(pages, Path("wiki"))] + ([(vault, Path())] if pages != vault else [])
    n = 0
    for base, prefix in trees:
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base)
            if any(x.startswith(".") for x in rel.parts) or any((base / Path(*rel.parts[:i + 1])).is_symlink()
                                                                 for i in range(len(rel.parts))):
                continue
            if base == vault and pages != vault and rel.parts[:1] == pages.relative_to(vault).parts[:1]:
                continue                                # the pages folder, done above
            if not p.is_file() or p.resolve() in covered or (raw.is_dir() and raw.resolve() in p.resolve().parents):
                continue
            if base == vault and rel == Path(MANIFEST):  # an imported wiki's old manifest; the export writes its own
                continue
            (dst / prefix / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst / prefix / rel)
            n += 1
    return n


def _copy_tree(src: Path, dst: Path) -> int:
    """Copy regular files under src to dst; symlinks and dot-files/folders are skipped. Returns the file count."""
    n = 0
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if any(x.startswith(".") for x in rel.parts) or any((src / Path(*rel.parts[:i + 1])).is_symlink()
                                                           for i in range(len(rel.parts))):
            continue
        if p.is_file():
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst / rel)
            n += 1
    return n


def _regular(p: Path) -> bool:
    return p.is_file() and not p.is_symlink()


def _mentions(line: str, rels: list[str]) -> bool:
    """line names one of the pages: its path, or a [[link]] to its file name."""
    low = line.lower()
    for rel in rels:
        path = rel[len("wiki/"):-len(".md")].lower()
        stem = path.rsplit("/", 1)[-1]
        if rel.lower() in low or ("/" in path and path in low) or re.search(r"\[\[(?:[^\]|#\n]*/)?" + re.escape(stem) + r"(?:\.md)?[\]|#]", low):
            return True
    return False


def _clear_out(out: Path, full: bool):
    if not out.exists():
        out.mkdir(parents=True)
        return
    if not out.is_dir() or out.is_symlink():
        raise SystemExit(f"{out} is not a folder")
    if (out / MANIFEST).is_file():
        try:
            had_private = json.loads((out / MANIFEST).read_text()).get("private_included")
        except (OSError, ValueError, AttributeError):
            had_private = None
        if had_private is not full:              # a share folder must never get private pages into its git history
            raise SystemExit(f"{out} holds a {'full backup' if had_private else 'share'} export; "
                             f"use another folder for a {'full backup' if full else 'share'}")
        for name in OWNED:
            p = out / name
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            elif p.exists() or p.is_symlink():
                p.unlink()
        return
    other = [p.name for p in out.iterdir() if not p.name.startswith(".") and p.name.lower() not in FIRST_EXPORT_OK]
    if other:
        raise SystemExit(f"{out} is not empty and holds no earlier export ({MANIFEST}); pick an empty folder")


def export_wiki(root: Path, agent: str, out: Path, full: bool = False) -> dict:
    from .service import MemoryService, front_matter
    root, out = Path(root).expanduser(), Path(out).expanduser().resolve()
    if not (root / agent).is_dir():
        raise SystemExit(f"no wiki for agent {agent!r} in {root}")
    for d in (root.resolve(), vault_dir(root, agent).resolve()):
        if out == d or d in out.parents or out in d.parents:
            raise SystemExit("the export folder must be outside the memory folder and the agent's wiki")
    svc = MemoryService(root, agent)
    _clear_out(out, full)

    pages, left_out, covered = 0, [], set()
    for rel, p in list_pages(root, agent):
        covered.add(p.resolve())
        text = p.read_text(errors="replace")
        superseded = rel.startswith("wiki/rules/rule-") and front_matter(text).get("valid_to")
        if not full and (svc._private(agent, rel, text) or superseded):
            left_out.append(rel)
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        pages += 1

    vault = vault_dir(root, agent)
    for name in ("index.md", "log.md"):
        src = special_file(root, agent, name)
        if full and src.parent.resolve() != vault.resolve():
            continue                                    # kept where it is, with the other files (below)
        if _regular(src):
            covered.add(src.resolve())
            lines = src.read_text(errors="replace").splitlines(keepends=True)
            (out / name).write_text("".join(l for l in lines if not (left_out and _mentions(l, left_out))))
    rules = vault_dir(root, agent) / "CLAUDE.md"
    if _regular(rules):
        shutil.copyfile(rules, out / "CLAUDE.md")
        covered.add(rules.resolve())
    raw = raw_dir(root, agent)
    sources = _copy_tree(raw, out / "raw") if raw.is_dir() and not raw.is_symlink() else 0

    files = _copy_other_files(root, agent, out / "files", covered, raw) if full else 0
    soul = root / ".persona" / "agents" / agent / "SOUL.md"
    if full and _regular(soul):
        shutil.copyfile(soul, out / "SOUL.md")
    facts = 0
    if full:
        con = svc._db()
        rows = con.execute("select key, value, as_of, valid_to, support, evidence, created from fact where ns = ? "
                           "order by key, as_of, id", (agent,)).fetchall()
        con.close()
        with (out / "facts.jsonl").open("w") as f:
            for r in rows:
                d = dict(zip(FACT_KEYS, r))
                d["evidence"] = json.loads(d["evidence"] or "[]")
                f.write(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n")
        facts = len(rows)
        con = svc._db()
        tabs = con.execute("select tbl, key from rtable where ns = ? order by tbl", (agent,)).fetchall()
        recs = con.execute("select tbl, data from record where ns = ? order by tbl, id", (agent,)).fetchall()
        con.close()
        with (out / "tables.jsonl").open("w") as f:
            for t, k in tabs:
                f.write(json.dumps({"table": t, "key": k}, ensure_ascii=False) + "\n")
            for t, d in recs:
                f.write(json.dumps({"table": t, "row": json.loads(d)}, ensure_ascii=False, sort_keys=True) + "\n")
        table_rows = len(recs)

    origin = {}                                     # a backup remembers a wiki that came from someone else
    if full:
        try:
            m = json.loads((root / agent / MANIFEST).read_text())
            if not m.get("private_included") or m.get("foreign"):
                origin = {"foreign": True, **({"sync_from": m["sync_from"]} if m.get("sync_from") else {})}
        except (OSError, ValueError, AttributeError):
            pass
        mark = root / agent / SYNC_MARK
        if _regular(mark):
            origin = {"foreign": True, "sync_from": mark.read_text().strip()}
    manifest = {"format": FORMAT, "agent": agent, "exported": datetime.date.today().isoformat(), "pages": pages,
                "sources": sources, "facts": facts, "private_included": full,
                **({"files": files, "table_rows": table_rows} if full else {}), **origin}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")
    return {**manifest, "out": str(out), "left_out": len(left_out)}


def _empty_wiki(root: Path, agent: str) -> bool:
    """A wiki that holds nothing yet (e.g. the one a fresh install creates): no pages, no filed sources."""
    p = root / agent
    raw = p / "raw"
    return (p.is_dir() and not p.is_symlink() and not list_pages(root, agent)
            and not (raw.is_dir() and any(raw.rglob("*"))))


def _is_url(s: str) -> bool:
    return "://" in s or bool(re.match(r"^[\w.-]+@[\w.-]+:", s))


def _read_tables(f: Path) -> dict:
    """tables.jsonl of a full export: {"table", "key"} lines, then {"table", "row"} lines. Checked whole before
    anything changes, like the facts."""
    from .service import COLUMN_RE, TABLE_RE
    out = {"tables": {}, "rows": []}
    if not f.is_file():
        return out
    for n, line in enumerate(f.read_text().split("\n"), 1):      # not splitlines: U+2028 may sit inside a value
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            t = d["table"]
            if not (isinstance(t, str) and TABLE_RE.fullmatch(t)):
                raise ValueError("bad table name")
            if "row" in d:
                r = d["row"]
                if t not in out["tables"] or not isinstance(r, dict) or not all(
                        isinstance(c, str) and COLUMN_RE.fullmatch(c) and (v is None or isinstance(v, (str, int, float, bool)))
                        for c, v in r.items()):
                    raise ValueError("bad row")
                k = out["tables"][t]
                if k and (r.get(k) is None or isinstance(r.get(k), bool) or str(r.get(k)).strip() == ""):
                    raise ValueError(f"row without key {k!r}")
                out["rows"].append((t, r))
            else:
                k = d.get("key")
                if k is not None and not (isinstance(k, str) and COLUMN_RE.fullmatch(k)):
                    raise ValueError("bad key column")
                out["tables"][t] = k
        except (ValueError, KeyError, TypeError) as e:
            raise SystemExit(f"{f.name} line {n} is not a valid table line ({e}); nothing was imported") from None
    return out


def _read_facts(f: Path) -> list[dict]:
    rows = []
    if not f.is_file():
        return rows
    for i, line in enumerate(f.read_text().split("\n"), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            ok = (isinstance(d, dict) and all(isinstance(d.get(k), str) and d[k] for k in ("key", "value", "as_of"))
                  and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d["as_of"])
                  and (d.get("valid_to") is None or isinstance(d["valid_to"], str))
                  and isinstance(d.get("support", 1), int) and isinstance(d.get("evidence", []), list))
        except ValueError:
            ok = False
        if not ok:
            raise SystemExit(f"facts.jsonl line {i} is not a valid fact")
        rows.append(d)
    return rows


def import_wiki(root: Path, agent: str, source: str, replace: bool = False) -> dict:
    from .server import check_agent
    from .service import MemoryService
    root = Path(root).expanduser()
    check_agent(agent)
    _check_name(root, agent)
    dest = root / agent
    empty = _empty_wiki(root, agent)                # an empty wiki (fresh install) may be filled
    if dest.is_symlink() or (dest.exists() and not empty and not (dest / MANIFEST).is_file()):
        raise SystemExit(f"{dest} is already a wiki that was not imported; pick another --agent name")
    if dest.exists() and not empty and not replace:
        raise SystemExit(f"{dest} was imported before; add --replace to update it from {source}")

    with tempfile.TemporaryDirectory() as tmp:
        if _is_url(source):
            src = Path(tmp) / "clone"
            r = subprocess.run(["git", "clone", "--depth", "1", "--quiet", "--", source, str(src)],
                               capture_output=True, text=True)
            if r.returncode:
                raise SystemExit(f"git clone failed: {r.stderr.strip()}")
        else:
            src = Path(source).expanduser().resolve()
        try:
            manifest = json.loads((src / MANIFEST).read_text())
        except (OSError, ValueError):
            raise SystemExit(f"{source} is not an agentknowledgehub export (no readable {MANIFEST})") from None
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise SystemExit(f"unsupported export format in {source}")
        facts = _read_facts(src / "facts.jsonl")
        tables = _read_tables(src / "tables.jsonl")

        root.mkdir(parents=True, exist_ok=True)
        stage = root / f".import-{agent}"          # a dot-folder is never a wiki; renamed into place when complete
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir()
        real = lambda d: d.is_dir() and not d.is_symlink()      # a linked folder in an export is never followed
        if real(src / "files"):                     # a backup's other files first: a page of the same name wins
            _copy_tree(src / "files", stage)
        pages = _copy_tree(src / "wiki", stage / "wiki") if real(src / "wiki") else 0
        sources = _copy_tree(src / "raw", stage / "raw") if real(src / "raw") else 0
        for name in ("CLAUDE.md", "index.md", "log.md", "SOUL.md", MANIFEST):
            if _regular(src / name):                # the agent's soul waits under a dot-name: the wiki may have its own SOUL.md
                shutil.copyfile(src / name, stage / (PERSONA_SOUL if name == "SOUL.md" else name))
        (stage / "wiki").mkdir(exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)

    if isinstance(manifest.get("sync_from"), str):    # a restored sync copy keeps being updated by that sync
        (dest / SYNC_MARK).write_text(manifest["sync_from"] + "\n")
    soul = root / ".persona" / "agents" / agent / "SOUL.md"
    from .init import AGENT_SOUL
    if _regular(dest / PERSONA_SOUL) and (not soul.exists() or soul.read_text() == AGENT_SOUL.format(agent=agent)):
        # a backup brings the agent's soul file back (over the untouched template only)
        soul.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(dest / PERSONA_SOUL, soul)
    lf = root / "layout.json"                       # an import always uses the wiki/ layout
    if lf.is_file():
        conf = json.loads(lf.read_text())
        if conf.pop(agent, None) is not None:
            lf.write_text(json.dumps(conf, indent=1))
    ensure_root(root, agent)

    svc = MemoryService(root, agent)
    con = svc._db()
    with con:
        con.execute("delete from fact where ns = ?", (agent,))
        con.execute("delete from search_cache where ns = ?", (agent,))
        con.execute("delete from asked where ns = ?", (agent,))
        con.execute("delete from rule where ns = ?", (agent,))
        con.execute("delete from record where ns = ?", (agent,))
        con.execute("delete from rtable where ns = ?", (agent,))
        now = datetime.datetime.now().timestamp()
        for t, k in tables["tables"].items():
            con.execute("insert into rtable(ns, tbl, key, created) values (?,?,?,?)", (agent, t, k, now))
        for t, r in tables["rows"]:
            k = MemoryService._row_key(r[tables["tables"][t]]) if tables["tables"][t] else None
            con.execute("insert into record(ns, tbl, k, data, updated) values (?,?,?,?,?)",
                        (agent, t, k, json.dumps(r, ensure_ascii=False, sort_keys=True), now))
        for d in facts:
            con.execute("insert into fact(ns, key, value, as_of, valid_to, support, evidence, created) "
                        "values (?,?,?,?,?,?,?,?)",
                        (agent, d["key"], d["value"], d["as_of"], d.get("valid_to"), d.get("support", 1),
                         json.dumps(d.get("evidence", [])), d.get("created")))
    rule_ids = {int(m.group(1)) for p in (dest / "wiki" / "rules").glob("rule-*.md")
                if (m := re.fullmatch(r"rule-(\d+)\.md", p.name))}
    warning = ""
    if rule_ids:
        taken = {r[0] for r in con.execute(f"select id from rule where ns != ? and id in "
                                           f"({','.join('?' * len(rule_ids))})", (agent, *rule_ids))}
        if taken:
            warning = (f"rule ids {sorted(taken)} are already used by another wiki here: its rule pages stay "
                       "searchable but rule_list will not show them")
        else:
            try:
                svc.rebuild_rules()
            except (KeyError, ValueError, IndexError, AttributeError):
                warning = "some rule pages could not be read: they stay searchable but rule_list will not show them"
    con.close()
    return {"agent": agent, "wiki": str(dest), "from": manifest.get("agent"), "exported": manifest.get("exported"),
            "pages": pages, "sources": sources, "facts": len(facts), "table_rows": len(tables["rows"]),
            "warning": warning}


# ---------- managing wikis: list, delete ----------
INDEX_SUFFIXES = (".db", ".db-wal", ".db-shm", ".npy", ".json", ".files.json", ".sources.json")


def repos_dir(root: Path) -> Path:
    """Where backup and share folders live: next to the memory folder, e.g. ~/agentknowledgehub-repos."""
    root = Path(root).expanduser()
    return root.parent / f"{root.name.lstrip('.')}-repos"


def _origin(folder: Path) -> str:
    if not (folder / ".git").exists():
        return ""
    r = subprocess.run(["git", "-C", str(folder), "remote", "get-url", "origin"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def wiki_list(root: Path) -> list[dict]:
    """Every wiki in the memory folder. Read-only: creates nothing."""
    root = Path(root).expanduser()
    out = []
    for p in sorted(root.iterdir()) if root.is_dir() else []:
        if not p.is_dir() or p.name.startswith("."):
            continue
        if p.is_symlink():
            kind = f"linked folder {p.resolve()}"
        elif (p / MANIFEST).is_file():
            try:
                m = json.loads((p / MANIFEST).read_text())
                kind = f"imported from '{m.get('agent')}' (exported {m.get('exported')})"
            except (OSError, ValueError, AttributeError):
                kind = "imported"
        else:
            kind = "own"
        out.append({"name": p.name, "pages": len(list_pages(root, p.name)), "kind": kind,
                    "backup": _origin(repos_dir(root) / f"{p.name}-backup"),
                    "share": _origin(repos_dir(root) / f"{p.name}-share")})
    return out


def wiki_delete(root: Path, agent: str, yes: bool = False) -> dict:
    """Move a wiki to <root>/.trash (a linked folder only loses its link; its files are never touched) and drop
    everything kept about it in .index: search index files, facts, rules, cached answers, proposals."""
    import sqlite3
    import time
    from .server import check_agent
    root = Path(root).expanduser()
    check_agent(agent)
    p = root / agent
    if not (p.is_dir() and not agent.startswith(".")):
        raise SystemExit(f"no wiki named {agent!r} in {root}")
    linked = p.is_symlink()
    pages = len(list_pages(root, agent))
    what = (f"the link to {p.resolve()} (the folder itself is kept)" if linked
            else f"{p} ({pages} pages) to {root / '.trash'}")
    if not yes:
        raise SystemExit(f"this removes wiki {agent!r}: {what}, plus its search index, facts, rules, tables and cached "
                         "answers. Run again with --yes to do it")
    idx = root / ".index"
    for name, tables in (("memservice.db", ("fact", "rule", "search_cache", "asked", "persona_proposal", "record", "rtable")),
                         ("proposals.db", ("proposal",))):
        if (idx / name).is_file():
            con = sqlite3.connect(idx / name, timeout=30)
            with con:
                for t in tables:
                    try:
                        con.execute(f"delete from {t} where ns = ?", (agent,))
                    except sqlite3.OperationalError:          # table not created yet
                        pass
            con.close()
    for suf in INDEX_SUFFIXES:
        (idx / f"{agent}{suf}").unlink(missing_ok=True)
    lf = root / "layout.json"
    if lf.is_file():
        conf = json.loads(lf.read_text())
        if conf.pop(agent, None) is not None:
            lf.write_text(json.dumps(conf, indent=1))
    trash = ""
    if linked:
        p.unlink()
    else:
        dst = root / ".trash" / f"{agent}-{time.strftime('%Y%m%d-%H%M%S')}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        p.rename(dst)
        trash = str(dst)
    still = []                                    # grants a later wiki of the same name would inherit
    try:
        acl = json.loads((idx / "acl.json").read_text())
        if isinstance(acl, dict) and (agent in acl or any(isinstance(v, dict) and any(
                isinstance(w, list) and agent in w for w in v.values()) for v in acl.values())):
            still.append(str(idx / "acl.json"))
    except (OSError, ValueError):
        pass
    try:
        if agent in json.loads((idx / "tokens.json").read_text()).values():
            still.append(str(idx / "tokens.json"))
    except (OSError, ValueError, AttributeError):
        pass
    return {"agent": agent, "linked": linked, "trash": trash, "still_named_in": still}


# ---------- private GitHub repos: backup, share ----------
REPO_NAME = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9-]*/)?[A-Za-z0-9][A-Za-z0-9_.-]*")
USER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")


def _gh(*args: str) -> subprocess.CompletedProcess:
    """Run the GitHub CLI (one place, so tests can replace it)."""
    try:
        return subprocess.run(["gh", *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise SystemExit("the GitHub CLI `gh` is not installed (https://cli.github.com); install it and run "
                         "`gh auth login`, or pass --repo <git URL> of a repo you created yourself") from None


def _git(folder: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r


def _is_remote(repo: str) -> bool:
    return _is_url(repo) or repo.startswith(("/", "~", "."))


def _connect(folder: Path, repo: str) -> str:
    """Give the folder an `origin`: a git URL as is, or a GitHub repo name, created private if it doesn't exist.
    Returns owner/name for a GitHub repo, "" for a plain URL."""
    if _is_remote(repo):
        _git(folder, "remote", "add", "origin", repo)
        return ""
    if not REPO_NAME.fullmatch(repo):
        raise SystemExit(f"bad repo name {repo!r}: use name or owner/name")
    if _gh("auth", "status").returncode:
        raise SystemExit("`gh` is not logged in: run `gh auth login`, or pass --repo <git URL>")
    v = _gh("repo", "view", repo, "--json", "nameWithOwner,visibility,url")
    if v.returncode == 0:
        info = json.loads(v.stdout)
        if info.get("visibility") != "PRIVATE":
            raise SystemExit(f"GitHub repo {info.get('nameWithOwner')} exists and is not private; pick another name")
        _git(folder, "remote", "add", "origin", info["url"])
        return info["nameWithOwner"]
    c = _gh("repo", "create", repo, "--private", "--source", str(folder), "--remote", "origin")
    if c.returncode:
        raise SystemExit(f"could not create the private repo {repo}: {c.stderr.strip()}")
    v = _gh("repo", "view", repo, "--json", "nameWithOwner")
    return json.loads(v.stdout)["nameWithOwner"] if v.returncode == 0 else repo


def _push(folder: Path, msg: str, repo: str | None, default_repo: str) -> dict:
    """Commit what changed in folder and push it to its origin (created as a private repo the first time)."""
    if not (folder / ".git").exists():
        _git(folder, "init", "-q")
    _git(folder, "add", "-A")
    committed = False
    if _git(folder, "diff", "--cached", "--quiet", check=False).returncode:
        who = [] if _git(folder, "config", "user.email", check=False).stdout.strip() else \
            ["-c", "user.name=agentknowledgehub", "-c", "user.email=agentknowledgehub@localhost"]
        subprocess.run(["git", "-C", str(folder), *who, "commit", "-qm", msg], check=True, capture_output=True)
        committed = True
    origin, slug = _origin(folder), ""
    if not origin:
        slug = _connect(folder, repo or default_repo)
        origin = _origin(folder)
    elif repo and repo not in origin:
        raise SystemExit(f"{folder} already pushes to {origin}; leave out --repo, or delete that folder to start over")
    if _git(folder, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0:
        _git(folder, "push", "-q", "-u", "origin", "HEAD")
    return {"folder": str(folder), "remote": origin, "slug": slug, "committed": committed}


def _publish(root: Path, agent: str, full: bool, repo: str | None) -> dict:
    root = Path(root).expanduser()
    kind = "backup" if full else "share"
    folder = repos_dir(root) / f"{agent}-{kind}"
    r = export_wiki(root, agent, folder, full=full)
    return {**r, **_push(folder, f"{kind} of wiki {agent}, {r['exported']}", repo,
                         f"{agent}-knowledge{'-backup' if full else ''}")}


# ---------- everything: all wikis, their facts and rules, profile, soul files, acl.json ----------
ALL_MANIFEST = "agentknowledgehub-backup.json"


def export_all(root: Path, out: Path) -> dict:
    """Full export of every wiki into out/wikis/<agent>/, plus .persona/ and acl.json. Never tokens.json."""
    root, out = Path(root).expanduser(), Path(out).expanduser().resolve()
    agents = [r["name"] for r in wiki_list(root)]
    if not agents:
        raise SystemExit(f"no wikis in {root}")
    if out.exists() and any(not p.name.startswith(".") for p in out.iterdir()) and not (out / ALL_MANIFEST).is_file():
        raise SystemExit(f"{out} is not empty and holds no earlier backup ({ALL_MANIFEST}); pick an empty folder")
    out.mkdir(parents=True, exist_ok=True)
    wikis = out / "wikis"
    if wikis.is_dir():                              # wikis deleted since the last backup leave it too
        for d in wikis.iterdir():
            if d.is_dir() and d.name not in agents and (d / MANIFEST).is_file():
                shutil.rmtree(d)
    totals = {"pages": 0, "facts": 0}
    for a in agents:
        r = export_wiki(root, a, wikis / a, full=True)
        totals["pages"] += r["pages"]; totals["facts"] += r["facts"]
    for p in ("persona", "acl.json"):
        q = out / p
        if q.is_dir():
            shutil.rmtree(q)
        elif q.exists():
            q.unlink()
    user = root / ".persona" / "user"
    if user.is_dir() and not user.is_symlink():
        _copy_tree(user, out / "persona" / "user")
    acl = root / ".index" / "acl.json"
    if _regular(acl):
        shutil.copyfile(acl, out / "acl.json")
    manifest = {"format": FORMAT, "exported": datetime.date.today().isoformat(), "agents": agents, **totals}
    (out / ALL_MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")
    return {**manifest, "out": str(out)}


def import_all(root: Path, source: str, replace: bool = False) -> dict:
    """Restore a whole-memory backup (folder or git URL). Checks every wiki name first, so nothing is half-restored
    because of a clash. Profile files and acl.json are restored only where this machine has none of its own."""
    from .init import PERSONA, USER_SOUL
    root = Path(root).expanduser()
    with tempfile.TemporaryDirectory() as tmp:
        if _is_url(source):
            src = Path(tmp) / "clone"
            r = subprocess.run(["git", "clone", "--depth", "1", "--quiet", "--", source, str(src)],
                               capture_output=True, text=True)
            if r.returncode:
                raise SystemExit(f"git clone failed: {r.stderr.strip()}")
        else:
            src = Path(source).expanduser().resolve()
        try:
            manifest = json.loads((src / ALL_MANIFEST).read_text())
            agents = [a for a in manifest["agents"] if (src / "wikis" / a / MANIFEST).is_file()]
        except (OSError, ValueError, KeyError, TypeError):
            raise SystemExit(f"{source} is not a whole-memory backup (no readable {ALL_MANIFEST}); "
                             "for a one-wiki export use: import <source> --agent <name>") from None
        clash = [a for a in agents if (root / a).is_symlink() or (root / a).exists() and not _empty_wiki(root, a)
                 and (not replace or not (root / a / MANIFEST).is_file())]
        if clash:
            raise SystemExit(f"these wikis already exist here: {', '.join(clash)}. Nothing was restored. "
                             "Restore into an empty memory folder (--root), or delete them first"
                             + ("" if replace else "; --replace updates wikis restored or imported before"))
        done = [import_wiki(root, a, str(src / "wikis" / a), replace=replace) for a in agents]
        kept = []
        for name, template in (("PERSONA.md", PERSONA), ("SOUL.md", USER_SOUL)):
            b, here = src / "persona" / "user" / name, root / ".persona" / "user" / name
            if _regular(b):
                if not here.exists() or here.read_text() == template:
                    here.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(b, here)
                elif here.read_text() != b.read_text():
                    kept.append(str(here))
        acl = root / ".index" / "acl.json"
        if _regular(src / "acl.json"):
            if not acl.exists():
                acl.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src / "acl.json", acl)
            elif acl.read_text() != (src / "acl.json").read_text():
                kept.append(str(acl))
    return {"agents": agents, "exported": manifest.get("exported"), "pages": sum(d["pages"] for d in done),
            "facts": sum(d["facts"] for d in done), "warnings": [d["warning"] for d in done if d["warning"]],
            "kept": kept}


def backup(root: Path, agent: str | None = None, repo: str | None = None) -> dict:
    """agent given: full export of that wiki. Else everything (export_all). Committed and pushed to a private repo."""
    if agent:
        return _publish(root, agent, True, repo)
    root = Path(root).expanduser()
    folder = repos_dir(root) / "knowledge-backup"
    r = export_all(root, folder)
    return {**r, **_push(folder, f"backup of all wikis, {r['exported']}", repo, "knowledge-backup")}


def share(root: Path, agent: str, repo: str | None = None, users: list[str] | None = None) -> dict:
    """Shareable export (no private pages) committed and pushed to its own private repo; invites users."""
    _check_users(users)
    r = _publish(root, agent, False, repo)
    return _invite(r, users)


def _check_users(users):
    for u in users or []:
        if not USER_NAME.fullmatch(u):
            raise SystemExit(f"bad GitHub user name {u!r}")


def _invite(r: dict, users: list[str] | None) -> dict:
    """Invite GitHub users to the repo just pushed: read-only where GitHub allows it (an organization's repo)."""
    if users:
        slug = r["slug"] or next((m.group(1) for m in [re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$",
                                                                  r["remote"])] if m), "")
        if not slug:
            raise SystemExit(f"pushed, but {r['remote']} is not a GitHub repo: invite people there yourself")
        for u in users:
            g = _gh("api", "-X", "PUT", f"repos/{slug}/collaborators/{u}", "-f", "permission=pull")
            if g.returncode and "Cannot assign" in (g.stderr + g.stdout):
                # a repo of a personal account has no read-only access: collaborators can always write
                g = _gh("api", "-X", "PUT", f"repos/{slug}/collaborators/{u}")
                r["can_write"] = True
            if g.returncode:
                raise SystemExit(f"could not invite {u}: {g.stderr.strip()}")
        r["invited"] = list(users)
    return r


# ---------- all own wikis without private pages, in one repo (what `sync` pushes for other people) ----------
SHARE_MANIFEST = "agentknowledgehub-share.json"


def own_wikis(root: Path) -> list[str]:
    """Your wikis: made here or restored from your own full backup. A wiki imported from someone else's share
    (or pulled by sync) is never passed on."""
    root = Path(root).expanduser()
    out = []
    for r in wiki_list(root):
        p = root / r["name"]
        if (p / SYNC_MARK).exists():
            continue
        if not p.is_symlink() and (p / MANIFEST).is_file():
            try:
                m = json.loads((p / MANIFEST).read_text())
                mine = m.get("private_included") is True and not m.get("foreign")
            except (OSError, ValueError, AttributeError):
                mine = False
            if not mine:
                continue
        out.append(r["name"])
    return out


def export_shared(root: Path, out: Path) -> dict:
    """Share export of every own wiki into out/wikis/<agent>/: no private pages, no facts, tables, profile,
    acl.json or soul files. Never mixed with a whole-memory backup folder."""
    root, out = Path(root).expanduser(), Path(out).expanduser().resolve()
    agents = own_wikis(root)
    if not agents:
        raise SystemExit(f"no wikis of your own in {root}")
    if out.exists() and any(not p.name.startswith(".") for p in out.iterdir()) and not (out / SHARE_MANIFEST).is_file():
        raise SystemExit(f"{out} is not empty and holds no earlier share of all wikis ({SHARE_MANIFEST}); "
                         "pick an empty folder")
    out.mkdir(parents=True, exist_ok=True)
    wikis = out / "wikis"
    if wikis.is_dir():                              # wikis deleted (or imported) since last time leave it too
        for d in wikis.iterdir():
            if d.is_dir() and d.name not in agents and (d / MANIFEST).is_file():
                shutil.rmtree(d)
    totals = {"pages": 0, "left_out": 0}
    for a in agents:
        r = export_wiki(root, a, wikis / a, full=False)
        totals["pages"] += r["pages"]; totals["left_out"] += r["left_out"]
    manifest = {"format": FORMAT, "agents": agents, "pages": totals["pages"]}
    (out / SHARE_MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")
    return {**manifest, "left_out": totals["left_out"], "out": str(out)}


def share_all(root: Path, repo: str | None = None, users: list[str] | None = None) -> dict:
    """export_shared committed and pushed to one private repo (default knowledge-share); invites users."""
    _check_users(users)
    root = Path(root).expanduser()
    folder = repos_dir(root) / "knowledge-share"
    r = export_shared(root, folder)
    return _invite({**r, **_push(folder, f"share of {len(r['agents'])} wikis", repo, "knowledge-share")}, users)
