"""Create the memory root and an agent's wiki, or link an existing Markdown folder as that agent's wiki.

Layout (default root ~/.agentknowledgehub):
    <root>/<agent>/CLAUDE.md          wiki rules the agent reads before ingesting (wiki_rules tool)
    <root>/<agent>/index.md, log.md   table of contents and append-only log
    <root>/<agent>/wiki/**.md         pages (the searchable memory)
    <root>/<agent>/raw/               immutable sources (source_add)
    <root>/.index/                    rebuildable search indexes, facts, cache, proposals, tokens, acl.json
    <root>/.persona/user/PERSONA.md   who the user is (edit by hand), SOUL.md how they want to be talked to
    <root>/.persona/agents/<agent>/SOUL.md   the agent's own mission and style (edit by hand)

Every non-dot folder in <root> is an agent's wiki, so keep other files out of the root.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

DEFAULT_ROOT = Path(os.environ.get("AGENTKNOWLEDGE_ROOT") or Path.home() / ".agentknowledgehub")

WIKI_RULES = """# Wiki rules

This folder is an agent's long-term memory, served by agentknowledgehub. Edit these rules to suit you:
the agent reads them (tool `wiki_rules`) before it adds knowledge.

## Layout
- `wiki/concepts/`: one page per idea, method or term.
- `wiki/sources/`: one summary page per filed source (paper, article, transcript).
- `wiki/notes/`: decisions, how-tos, anything else worth keeping.
- `wiki/private/`: pages only this agent may read (also: `private: true` in front matter).
- `raw/`: original sources, never edited after filing.
- `index.md`: one line per page with a [[link]] and a one-line description.
- `log.md`: append-only, newest last: `## [YYYY-MM-DD] <op> | <title>`.

## Page format
- First line `# Title`; short paragraphs; link related pages with [[page-slug]].
- End every page with a `## Sources` section citing `raw/...` files or URLs.
- Prefer updating an existing page over creating a near-duplicate.
"""

INDEX = "# Index\n\n## Concepts\n\n## Sources\n\n## Notes\n"
PERSONA = """# About me
<!-- Edit this file: agents read it at the start of a session (persona_get). Keep it under 40 lines. -->
- Name / role:
- Interests and current projects:
- Tools I use:
"""
USER_SOUL = """# How I want to be talked to
<!-- Edit this file. Keep it under 40 lines. -->
- Lead with the answer; keep it short.
"""
AGENT_SOUL = """# {agent}
<!-- This agent's mission and style (soul_get). Edit this file. Keep it under 40 lines. -->
- Mission:
- Style:
"""


def _write_new(p: Path, text: str):
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _check_name(root: Path, agent: str):
    if agent.lower().endswith(".json"):
        raise SystemExit(f"bad agent name {agent!r}: names ending in .json are reserved")
    if root.is_dir():
        clash = [p.name for p in root.iterdir() if p.name != agent and p.name.casefold() == agent.casefold()]
        if clash:
            raise SystemExit(f"agent {agent!r} differs from existing {clash[0]!r} only by case; use the same name")


def ensure_root(root: Path, agent: str) -> Path:
    """Create what is missing for one agent; never overwrites a file. Returns the agent's folder."""
    root = Path(root).expanduser()
    _check_name(root, agent)
    (root / ".index").mkdir(parents=True, exist_ok=True)
    v = root / agent
    if not v.exists():
        today = datetime.date.today().isoformat()
        for sub in ("wiki/concepts", "wiki/sources", "wiki/notes", "raw"):
            (v / sub).mkdir(parents=True, exist_ok=True)
        _write_new(v / "CLAUDE.md", WIKI_RULES)
        _write_new(v / "index.md", INDEX)
        _write_new(v / "log.md", f"# Log\n\n## [{today}] init | wiki created\n")
    _write_new(root / ".persona" / "user" / "PERSONA.md", PERSONA)
    _write_new(root / ".persona" / "user" / "SOUL.md", USER_SOUL)
    _write_new(root / ".persona" / "agents" / agent / "SOUL.md", AGENT_SOUL.format(agent=agent))
    return v


def link_vault(root: Path, agent: str, vault: Path) -> Path:
    """Use an existing Markdown folder (e.g. an Obsidian vault) as the agent's wiki, through a symlink.
    A folder without a wiki/ subfolder is used whole: its .md files are the pages (layout.json "pages": ".")."""
    root, vault = Path(root).expanduser(), Path(vault).expanduser().resolve()
    if not vault.is_dir():
        raise SystemExit(f"not a folder: {vault}")
    rr = root.resolve()
    if rr == vault or rr in vault.parents or vault in rr.parents:
        raise SystemExit("the vault and the memory folder must not contain each other")
    _check_name(root, agent)
    link = root / agent
    if link.exists() or link.is_symlink():
        raise SystemExit(f"{link} already exists; pick another --agent name or remove it")
    root.mkdir(parents=True, exist_ok=True)
    link.symlink_to(vault, target_is_directory=True)
    if not (vault / "wiki").is_dir():
        lf = root / "layout.json"
        conf = json.loads(lf.read_text()) if lf.is_file() else {}
        conf[agent] = {"pages": "."}
        lf.write_text(json.dumps(conf, indent=1))
    ensure_root(root, agent)
    return link
