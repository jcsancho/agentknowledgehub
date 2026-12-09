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
from .vault import list_pages, raw_dir, special_file, vault_dir

MANIFEST = "agentknowledgehub-export.json"
FORMAT = 1
OWNED = ("wiki", "raw", "CLAUDE.md", "index.md", "log.md", "facts.jsonl", MANIFEST)  # what export writes
FIRST_EXPORT_OK = {"readme.md", "license"}      # a fresh GitHub repo may hold these; anything else is refused
FACT_KEYS = ("key", "value", "as_of", "valid_to", "support", "evidence", "created")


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
        if rel.lower() in low or path in low or re.search(r"\[\[(?:[^\]|#\n]*/)?" + re.escape(stem) + r"(?:\.md)?[\]|#]", low):
            return True
    return False


def _clear_out(out: Path):
    if not out.exists():
        out.mkdir(parents=True)
        return
    if not out.is_dir() or out.is_symlink():
        raise SystemExit(f"{out} is not a folder")
    if (out / MANIFEST).is_file():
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
    _clear_out(out)

    pages, left_out = 0, []
    for rel, p in list_pages(root, agent):
        text = p.read_text(errors="replace")
        superseded = rel.startswith("wiki/rules/rule-") and front_matter(text).get("valid_to")
        if not full and (svc._private(agent, rel, text) or superseded):
            left_out.append(rel)
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text)
        pages += 1

    for name in ("index.md", "log.md"):
        src = special_file(root, agent, name)
        if _regular(src):
            lines = src.read_text(errors="replace").splitlines(keepends=True)
            (out / name).write_text("".join(l for l in lines if not (left_out and _mentions(l, left_out))))
    rules = vault_dir(root, agent) / "CLAUDE.md"
    if _regular(rules):
        shutil.copyfile(rules, out / "CLAUDE.md")
    raw = raw_dir(root, agent)
    sources = _copy_tree(raw, out / "raw") if raw.is_dir() and not raw.is_symlink() else 0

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

    manifest = {"format": FORMAT, "agent": agent, "exported": datetime.date.today().isoformat(), "pages": pages,
                "sources": sources, "facts": facts, "private_included": full}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")
    return {**manifest, "out": str(out), "left_out": len(left_out)}


def _is_url(s: str) -> bool:
    return "://" in s or bool(re.match(r"^[\w.-]+@[\w.-]+:", s))


def _read_facts(f: Path) -> list[dict]:
    rows = []
    if not f.is_file():
        return rows
    for i, line in enumerate(f.read_text().splitlines(), 1):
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
    if dest.is_symlink() or (dest.exists() and not (dest / MANIFEST).is_file()):
        raise SystemExit(f"{dest} is already a wiki that was not imported; pick another --agent name")
    if dest.exists() and not replace:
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

        root.mkdir(parents=True, exist_ok=True)
        stage = root / f".import-{agent}"          # a dot-folder is never a wiki; renamed into place when complete
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir()
        pages = _copy_tree(src / "wiki", stage / "wiki") if (src / "wiki").is_dir() else 0
        sources = _copy_tree(src / "raw", stage / "raw") if (src / "raw").is_dir() else 0
        for name in ("CLAUDE.md", "index.md", "log.md", MANIFEST):
            if _regular(src / name):
                shutil.copyfile(src / name, stage / name)
        (stage / "wiki").mkdir(exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)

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
        con.execute("delete from rule where ns = ?", (agent,))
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
            "pages": pages, "sources": sources, "facts": len(facts), "warning": warning}
