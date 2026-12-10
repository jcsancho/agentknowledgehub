"""install: move the wikis of existing agents into the memory folder and wire each agent to the server.

An agents folder holds one folder per Claude Code agent (a CLAUDE.md inside), e.g. ~/agents/x-content.
Folders with only an AGENTS.md (Codex) are listed as skipped: Codex reads neither .mcp.json nor .claude/.
For each agent with a wiki folder named <agent>-wiki (or exactly one *-wiki folder):

  1. move the wiki to <root>/<agent> and leave a link at the old path, so every script, note or path in the
     agent's instructions still works (a wiki without a wiki/ subfolder gets layout.json "pages": ".")
  2. add the agentknowledgehub server to the agent's .mcp.json (other servers are kept)
  3. approve it and allow its tools in the agent's .claude/settings.local.json, so it starts without a prompt
     (Claude Code reads that file only in a folder it already trusts; a folder you run the agent in is trusted)
  4. append a short "Memory: Agent Knowledge Hub" section to the agent's CLAUDE.md (once)

Agents without a wiki are skipped unless create_missing: then they get a new wiki in <root>/<agent>, linked
back the same way. Nothing is indexed here: the server builds indexes in the background on its first start.
Running it again changes nothing that is already done. It never runs git.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from .init import DEFAULT_ROOT, ensure_root
from .server import AGENT_RE
from .share import _empty_wiki

SERVER = "agentknowledgehub"
SOURCE = "git+https://github.com/jcsancho/agentknowledgehub"
TOOLS = f"mcp__{SERVER}__*"
MARK = "<!-- agentknowledgehub -->"
SECTION = """
{mark}
## Memory: Agent Knowledge Hub
Your wiki `{wiki}` (its files live in `{home}`) is served by the MCP server `agentknowledgehub` as agent
`{agent}`. Use its tools rather than editing the files by hand:
- Start of a session: `persona_get` (who the user is) and `soul_get` (who you are).
- Before answering from memory: `memory_search` first, then `memory_get` for a whole page.
- To add knowledge: the `ingest` prompt (`wiki_rules`, `source_add`, `memory_write`, `page_patch`,
  `index_update`, `log_append`, `wiki_check`); dated values with `fact_record`.
- `cache_save` an answer only when `memory_search` returned `asked_before: true`.
- If the server is not connected, edit the wiki files directly.
<!-- /agentknowledgehub -->
"""


def _wiki_of(folder: Path) -> tuple[Path | None, str]:
    named = folder / f"{folder.name}-wiki"
    if named.is_dir():
        return named, ""
    found = sorted(p for p in folder.iterdir() if p.name.endswith("-wiki") and p.is_dir())
    if len(found) == 1:
        return found[0], ""
    return None, ("several *-wiki folders: " + ", ".join(p.name for p in found)) if found else "no wiki"


def plan(root: Path, agents_dir: Path, only: list[str] | None = None, skip: list[str] | None = None,
         create_missing: bool = False) -> list[dict]:
    """One row per agent folder: action move | create | done | skip, with the reason for a skip. Read-only."""
    root, agents_dir = Path(root).expanduser().resolve(), Path(agents_dir).expanduser().resolve()
    if not agents_dir.is_dir():
        raise SystemExit(f"not a folder: {agents_dir}")
    rr = root.resolve()
    if agents_dir.resolve() == rr or rr in agents_dir.resolve().parents:
        raise SystemExit("the agents folder must not be inside the memory folder")
    lf = root / "layout.json"
    if lf.is_file() and not isinstance(_read_json(lf), dict):
        raise SystemExit(f"{lf} is not valid JSON; fix it first")
    names = {p.name for p in agents_dir.iterdir() if p.is_dir()}
    unknown = sorted(set(only or []) - names | set(skip or []) - names)
    if unknown:
        raise SystemExit(f"no such agent folder in {agents_dir}: {', '.join(unknown)}")
    taken = {p.name.casefold(): p.name for p in root.iterdir()} if root.is_dir() else {}
    rows = []
    for folder in sorted(p for p in agents_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        name = folder.name
        if only and name not in only or skip and name in skip:
            continue
        if not (folder / "CLAUDE.md").is_file():
            if (folder / "AGENTS.md").is_file():
                rows.append({"agent": name, "folder": str(folder), "wiki": None, "action": "skip",
                             "why": "Codex agent (AGENTS.md only): connect it by hand, see the README"})
            continue                                      # not an agent folder
        row = {"agent": name, "folder": str(folder), "wiki": None, "action": "skip", "why": ""}
        rows.append(row)
        if not AGENT_RE.fullmatch(name) or name.lower().endswith(".json"):
            row["why"] = "folder name is not a valid agent name"
            continue
        if taken.get(name.casefold(), name) != name:
            row["why"] = f"differs from wiki {taken[name.casefold()]!r} in the memory folder only by case"
            continue
        wiki, why = _wiki_of(folder)
        dest = root / name
        problem = _wiring_problem(folder, name, root)
        if problem:
            row["why"] = problem
            continue
        if wiki is None:
            if why == "no wiki" and create_missing:
                spot = folder / f"{name}-wiki"
                if spot.exists() or spot.is_symlink():
                    row["why"] = f"{spot.name} exists but is not a folder"
                    continue
                if (dest.exists() or dest.is_symlink()) and not _empty_wiki(root, name):
                    row["why"] = f"no wiki here, and {dest} already exists"
                    continue
                row.update(action="create", wiki=str(folder / f"{name}-wiki"))
            else:
                row["why"] = why
            continue
        row["wiki"] = str(wiki)
        if wiki.is_symlink():
            if wiki.resolve() == dest.resolve() and dest.is_dir() and not dest.is_symlink():
                row["action"] = "done"
            else:
                row["why"] = f"the wiki is a link to {wiki.resolve()}; move it by hand"
            continue
        if dest.is_symlink():
            if dest.resolve() != wiki.resolve():
                row["why"] = f"{dest} is a link to another folder"
                continue
        elif dest.exists() and not _empty_wiki(root, name):
            row["why"] = f"a wiki named {name!r} is already in the memory folder"
            continue
        out = _links_out(wiki)
        if out:
            row["why"] = f"{out} is a relative link to outside the wiki and would break: move it by hand"
            continue
        row["action"] = "move"
    return rows


def _links_out(wiki: Path) -> str:
    """The first relative symlink inside the wiki whose target lies outside it (a move would break it)."""
    top = wiki.resolve()
    for d, dirs, files in os.walk(wiki):
        for n in dirs + files:
            p = Path(d) / n
            if p.is_symlink() and not os.path.isabs(os.readlink(p)):
                t = (p.parent / os.readlink(p)).resolve()
                if t != top and top not in t.parents:
                    return str(p.relative_to(wiki))
    return ""


def _serves(old: dict, agent: str, root: Path) -> bool:
    """An existing .mcp.json entry that already runs this server for this agent on this memory folder."""
    args = [str(a) for a in old.get("args") or []]
    def after(flag):
        return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None
    there = Path(after("--root")).expanduser().resolve() if after("--root") else DEFAULT_ROOT.expanduser().resolve()
    return "serve" in args and after("--agent") == agent and there == root


def _wiring_problem(folder: Path, agent: str, root: Path) -> str:
    """Why the agent can't be wired automatically, checked before anything moves; '' when it can."""
    mcp = _read_json(folder / ".mcp.json")
    if mcp is None:
        return ".mcp.json is not valid JSON"
    servers = mcp.get("mcpServers", {})
    if not isinstance(servers, dict) or not all(isinstance(v, dict) for v in servers.values()):
        return ".mcp.json has an unexpected shape"
    old = servers.get(SERVER)
    if old is not None and not _serves(old, agent, root):
        return f".mcp.json already has its own {SERVER} entry for another agent or folder: check it by hand"
    try:
        (folder / "CLAUDE.md").read_text()
    except (OSError, UnicodeDecodeError):
        return "CLAUDE.md can't be read as text"
    st = _read_json(folder / ".claude" / "settings.local.json")
    if st is None:
        return ".claude/settings.local.json is not valid JSON"
    if not isinstance(st.get("permissions", {}), dict) or not isinstance(st.get("permissions", {}).get("allow", []), list) \
            or not all(isinstance(st.get(k, []), list) for k in ("enabledMcpjsonServers", "disabledMcpjsonServers")):
        return ".claude/settings.local.json has an unexpected shape"
    return ""


def _move(src: Path, dest: Path, stage: Path):
    """Rename when both sit on one disk; otherwise copy to a staging folder first, so a failed copy leaves src."""
    try:
        os.rename(src, dest)
    except OSError:
        shutil.rmtree(stage, ignore_errors=True)          # left over from an earlier failed copy
        try:
            shutil.copytree(src, stage, symlinks=True)
            os.rename(stage, dest)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        try:
            shutil.rmtree(src)
        except OSError:                                 # the copy is complete: set what is left aside, keep going
            os.rename(src, src.with_name(f".{src.name}-leftover-{time.strftime('%Y%m%d-%H%M%S')}"))


def _make_room(root: Path, name: str):
    dest = root / name
    if dest.is_symlink():                               # the old way: the memory folder linked to the wiki
        dest.unlink()
    elif dest.exists():                                 # an empty wiki made by a first `serve`
        trash = root / ".trash"
        trash.mkdir(exist_ok=True)
        os.rename(dest, trash / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")


def _server_entry(root: Path, agent: str) -> dict:
    # always name the folder: an agent started without AGENTKNOWLEDGE_ROOT must still find its wiki
    return {"command": "uvx", "args": ["--quiet", "--from", SOURCE, SERVER, "serve", "--agent", agent,
                                       "--root", str(root.resolve())]}


def _read_json(f: Path) -> dict | None:
    if not f.is_file():
        return {}
    try:
        d = json.loads(f.read_text() or "{}")
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _write_json(f: Path, d: dict):
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{f.name}.tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    if f.exists():
        os.chmod(tmp, f.stat().st_mode & 0o7777)          # keep a 0600 file (it may hold tokens) private
    os.replace(tmp, f)


def wire(root: Path, folder: Path, agent: str, wiki: Path) -> list[str]:
    """Add the server to .mcp.json, approve it in .claude/settings.local.json and add the CLAUDE.md section.
    Returns what changed; anything left alone is said with a reason."""
    notes = []
    entry = _server_entry(root, agent)
    f = folder / ".mcp.json"
    d = _read_json(f)
    servers = d.setdefault("mcpServers", {})
    if servers.get(SERVER) is None:                   # plan() skipped entries that serve something else
        servers[SERVER] = entry
        _write_json(f, d)
        notes.append(".mcp.json: server added")
    f = folder / ".claude" / "settings.local.json"
    d = _read_json(f)
    on = d.get("enabledMcpjsonServers") or []
    off = d.get("disabledMcpjsonServers") or []
    if SERVER in off:
        notes.append(f"settings: {SERVER} is disabled there; left alone")
    else:
        changed = False
        if SERVER not in on and not d.get("enableAllProjectMcpServers"):
            d["enabledMcpjsonServers"] = on + [SERVER]
            changed = True
        allow = d.setdefault("permissions", {}).setdefault("allow", [])
        if TOOLS not in allow:
            allow.append(TOOLS)
            changed = True
        if changed:
            _write_json(f, d)
            notes.append("settings: server approved, its tools allowed")
    claude = folder / "CLAUDE.md"
    text = claude.read_text()
    if MARK not in text:
        rel = os.path.relpath(wiki, folder) + "/"
        claude.write_text(text.rstrip("\n") + "\n" + SECTION.format(mark=MARK, wiki=rel, home=root / agent,
                                                                    agent=agent))
        notes.append(f"{claude.name}: memory section added")
    return notes


def apply(root: Path, rows: list[dict]) -> list[dict]:
    """Carry out a plan from plan(). Every row that is not a skip ends up moved (or created) and wired."""
    root = Path(root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    for row in rows:
        if row["action"] == "skip":
            continue
        try:
            row["changes"] = _one(root, row)
        except Exception as e:                          # report it and go on with the other agents
            row["changes"] = [f"FAILED: {type(e).__name__}: {e}"]
    return rows


def _one(root: Path, row: dict) -> list[str]:
    name, folder, wiki = row["agent"], Path(row["folder"]), Path(row["wiki"])
    dest = root / name
    if row["action"] in ("move", "create"):
        _make_room(root, name)
        if row["action"] == "move":
            _move(wiki, dest, root / f".install-{name}")
            try:
                wiki.symlink_to(dest, target_is_directory=True)
            except OSError:
                _move(dest, wiki, folder / f".install-{name}")      # put it back
                raise
        else:
            ensure_root(root, name)                 # a new wiki
            wiki.symlink_to(dest, target_is_directory=True)
    if not (dest / "wiki").is_dir():                # also on a re-run, so a move that failed half-way is repaired
        lf = root / "layout.json"
        conf = _read_json(lf) or {}
        if name not in conf:
            conf[name] = {"pages": "."}
            _write_json(lf, conf)
    ensure_root(root, name)                         # the profile files of a moved wiki
    return wire(root, folder, name, wiki)
