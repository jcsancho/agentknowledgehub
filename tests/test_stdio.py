"""stdio mode end to end (the way Claude Code runs the plugin), init, and linking an existing vault."""
import asyncio
import json
import os
import sys

import pytest

pytest.importorskip("fastembed")
pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

import mcpclient as c  # noqa: E402


async def session(root, agent, fn):
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "agentknowledgehub", "serve", "--root", str(root), "--agent", agent],
                                   env={**os.environ})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(s)


def test_stdio_round_trip_on_fresh_root(tmp_path):
    root = tmp_path / "mem"

    async def fn(s):
        who = await c.call(s, "whoami")
        w = await c.call(s, "memory_write", page="wiki/notes/heron.md",
                         text="# Heron\n\nThe Heron router reached 81.5% on Tidepool.\n\n## Sources\n\n- note\n")
        hits = await c.call(s, "memory_search", query="Heron router Tidepool accuracy", cached=False)
        f = await c.call(s, "fact_record", key="heron.tidepool", value="81.5%", source="note", as_of="2026-01-01")
        cur = await c.call(s, "fact_current", key="heron.tidepool")
        saved = await c.call(s, "cache_save", question="What did Heron reach on Tidepool?", answer="81.5%",
                             pages=["wiki/notes/heron.md"])
        rules = await c.call(s, "wiki_rules")
        return who, w, hits, f, cur, saved, rules

    who, w, hits, f, cur, saved, rules = asyncio.run(session(root, "me", fn))
    assert who == {"agent": "me"}
    assert any(h["page"] == "wiki/notes/heron.md" for h in hits["hits"])
    assert cur["current"]["value"] == "81.5%"
    assert "Wiki rules" in rules["claude_md"]
    assert (root / "me" / "wiki" / "notes" / "heron.md").is_file()
    assert (root / ".persona" / "user" / "PERSONA.md").is_file()


def test_stdio_rejects_bad_agent_name(tmp_path):
    import subprocess
    r = subprocess.run([sys.executable, "-m", "agentknowledgehub", "serve", "--root", str(tmp_path), "--agent", "../x"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "bad agent name" in r.stderr


def test_init_links_existing_vault_without_wiki_folder(tmp_path):
    from agentknowledgehub.fleet import FleetMemory
    from agentknowledgehub.init import link_vault
    from agentknowledgehub.service import MemoryService
    vault = tmp_path / "Obsidian"
    (vault / "Projects").mkdir(parents=True)
    (vault / "Projects" / "plover.md").write_text("# Plover\n\nThe Plover launch is set for March.\n")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "secret.md").write_text("# hidden\n\nThe Wren token is abc.\n")
    root = tmp_path / "mem"
    link_vault(root, "notes", vault)
    assert json.loads((root / "layout.json").read_text()) == {"notes": {"pages": "."}}
    FleetMemory._indexes.clear()
    svc = MemoryService(root, "notes")
    pages = [h["page"] for h in svc.search("Plover launch", cached=False)["hits"]]
    assert "wiki/Projects/plover.md" in pages
    assert all(".obsidian" not in p for p in [h["page"] for h in svc.search("Wren token", cached=False)["hits"]])
    svc.write("wiki/Projects/new.md", "# New\n\nAdded by the agent.\n")
    assert (vault / "Projects" / "new.md").is_file()          # writes land in the user's vault
    assert not (vault / "CLAUDE.md").exists()                  # init never adds files to a linked vault


def test_init_refuses_vault_inside_root(tmp_path):
    from agentknowledgehub.init import link_vault
    (tmp_path / "mem" / "inner").mkdir(parents=True)
    with pytest.raises(SystemExit):
        link_vault(tmp_path / "mem", "x", tmp_path / "mem" / "inner")
