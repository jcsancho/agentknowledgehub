"""Where a namespace's files live on disk.

A page is always named by its logical path "wiki/<path>.md" (refs, cache sources, rules, proposals all use
it). On disk the pages sit in <root>/<ns>/<pages>/<path>.md, where <pages> is "wiki" unless
<root>/layout.json says otherwise, e.g. {"notes": {"pages": "."}} for a vault with no wiki/ folder.

Never pages: index.md, log.md and CLAUDE.md at the top of the pages folder, anything under raw/ when the
pages folder is the vault itself, and anything inside a dot-folder (.obsidian, .trash, .git).
index.md and log.md live at the vault root when present there, otherwise in the pages folder.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

NOT_PAGES = {"index.md", "log.md", "claude.md", "agents.md"}


def _conf(root: Path, ns: str) -> dict:
    f = Path(root) / "layout.json"
    if f.is_file():
        try:
            return json.loads(f.read_text()).get(ns, {})
        except (ValueError, AttributeError):
            return {}
    return {}


def vault_dir(root: Path, ns: str) -> Path:
    return Path(root) / ns


def pages_dir(root: Path, ns: str) -> Path:
    sub = _conf(root, ns).get("pages", "wiki")
    if not isinstance(sub, str) or sub.startswith("/") or ".." in Path(sub).parts:
        sub = "wiki"
    return vault_dir(root, ns) / sub


def is_page_rel(root: Path, ns: str, rel: str) -> bool:
    """rel is a logical page path that may be indexed / served."""
    if not isinstance(rel, str) or not rel.startswith("wiki/") or not rel.endswith(".md") or "\\" in rel:
        return False
    parts = rel.split("/")[1:]
    if any(x in ("", ".", "..") or x.startswith(".") for x in parts):
        return False
    if len(parts) == 1 and parts[0].lower() in NOT_PAGES:
        return False
    if pages_dir(root, ns) == vault_dir(root, ns) and parts[0].lower() == "raw":   # macOS: Raw/ is raw/
        return False
    return True


def page_file(root: Path, ns: str, rel: str) -> Path:
    """Disk path of a logical page path (no existence check; callers validate rel first)."""
    return pages_dir(root, ns) / rel[len("wiki/"):]


def _inside(p: Path, d: Path) -> bool:
    """p is a real file or folder under d: no symlinked component between d and p (d itself may be a link)."""
    try:
        rel = p.relative_to(d)
    except ValueError:
        return False
    cur = d
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def safe_page_file(root: Path, ns: str, rel: str) -> Path:
    """page_file, refusing a page (or a folder on its way) that is a symlink, so reads and writes stay in the vault."""
    p = page_file(root, ns, rel)
    if not _inside(p, pages_dir(root, ns)):
        raise PermissionError(f"{rel} is a symlink (or sits under one); the memory server does not read or write "
                              "through links, edit the link's target page instead")
    return p


def list_pages(root: Path, ns: str) -> list[tuple[str, Path]]:
    """(logical rel, file) for every page, sorted. Symlinked files and folders inside the vault are skipped."""
    d = pages_dir(root, ns)
    if not d.is_dir():
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(d, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [x for x in dirnames if not x.startswith(".") and not (here / x).is_symlink()]
        for fn in filenames:
            p = here / fn
            if not fn.endswith(".md") or p.is_symlink() or not p.is_file():
                continue
            rel = "wiki/" + p.relative_to(d).as_posix()
            if is_page_rel(root, ns, rel):
                out.append((rel, p))
    return sorted(out)


def special_file(root: Path, ns: str, name: str) -> Path:
    """index.md / log.md: in the pages folder if present there (several vaults keep wiki/index.md), else at the
    vault root (created there if neither exists)."""
    p = pages_dir(root, ns) / name
    v = vault_dir(root, ns) / name
    return p if p.exists() and not v.exists() else v


def raw_dir(root: Path, ns: str) -> Path:
    return vault_dir(root, ns) / "raw"
