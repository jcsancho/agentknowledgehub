"""install: move existing agents' wikis into the memory folder and wire each agent (temp folders only)."""
import json
from pathlib import Path

import pytest

from agentknowledgehub.cli import main
from agentknowledgehub.install import MARK, TOOLS, apply, plan
from agentknowledgehub.init import ensure_root
from agentknowledgehub.vault import list_pages


def agent(agents: Path, name: str, wiki: dict | None = None, wiki_name: str | None = None) -> Path:
    f = agents / name
    f.mkdir(parents=True)
    (f / "CLAUDE.md").write_text(f"# {name}\n")
    for rel, text in (wiki or {}).items():
        p = f / (wiki_name or f"{name}-wiki") / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return f


@pytest.fixture
def dirs(tmp_path):
    return tmp_path / "mem", tmp_path / "agents"


def acts(rows):
    return {r["agent"]: (r["action"], r["why"]) for r in rows}


def test_move_links_back_and_wires_the_agent(dirs):
    root, agents = dirs
    f = agent(agents, "alpha", {"wiki/heron.md": "# Heron\n\nThe Heron router reached 81.5%.\n", "index.md": "# Index\n"})
    (f / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    rows = apply(root, plan(root, agents))
    assert acts(rows) == {"alpha": ("move", "")}
    assert (root / "alpha").is_dir() and not (root / "alpha").is_symlink()
    assert (f / "alpha-wiki").is_symlink() and (f / "alpha-wiki").resolve() == (root / "alpha").resolve()
    assert [r for r, _ in list_pages(root, "alpha")] == ["wiki/heron.md"]
    mcp = json.loads((f / ".mcp.json").read_text())["mcpServers"]
    assert mcp["other"] == {"command": "x"}
    args = mcp["agentknowledgehub"]["args"]
    assert args[args.index("--agent") + 1] == "alpha" and args[args.index("--root") + 1] == str(root.resolve())
    st = json.loads((f / ".claude" / "settings.local.json").read_text())
    assert st["enabledMcpjsonServers"] == ["agentknowledgehub"] and st["permissions"]["allow"] == [TOOLS]
    text = (f / "CLAUDE.md").read_text()
    assert text.count(MARK) == 1 and "`alpha-wiki/`" in text
    assert (root / ".persona" / "agents" / "alpha" / "SOUL.md").is_file()
    again = plan(root, agents)                                    # a second run changes nothing
    assert acts(again) == {"alpha": ("done", "")}
    assert apply(root, again)[0]["changes"] == [] and (f / "CLAUDE.md").read_text() == text


def test_wiki_without_wiki_folder_gets_layout(dirs):
    root, agents = dirs
    agent(agents, "tube", {"a.md": "# A\n\nTranscript notes.\n", "index.md": "# Index\n", "topics/b.md": "# B\n"},
          wiki_name="tube-wiki")
    apply(root, plan(root, agents))
    assert json.loads((root / "layout.json").read_text()) == {"tube": {"pages": "."}}
    assert sorted(r for r, _ in list_pages(root, "tube")) == ["wiki/a.md", "wiki/topics/b.md"]


def test_skips_and_create_missing(dirs, tmp_path):
    root, agents = dirs
    agent(agents, "nowiki")
    agent(agents, "two", {"wiki/x.md": "# X\n"}, wiki_name="a-wiki")
    (agents / "two" / "b-wiki").mkdir()
    agent(agents, "taken", {"wiki/x.md": "# X\n"})
    ensure_root(root, "taken"); (root / "taken" / "wiki" / "mine.md").write_text("# Mine\n")
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir()
    agent(agents, "linked")
    (agents / "linked" / "linked-wiki").symlink_to(elsewhere)
    (agents / "notes").mkdir()                                    # no CLAUDE.md: not an agent
    rows = plan(root, agents)
    a = acts(rows)
    assert a["nowiki"] == ("skip", "no wiki") and a["two"][1].startswith("several") and "notes" not in a
    assert a["taken"][0] == "skip" and a["linked"][0] == "skip"
    apply(root, rows)
    assert not (agents / "nowiki" / "nowiki-wiki").exists()
    assert (agents / "taken" / "taken-wiki").is_dir() and not (agents / "taken" / "taken-wiki").is_symlink()
    rows = apply(root, plan(root, agents, only=["nowiki"], create_missing=True))
    assert acts(rows) == {"nowiki": ("create", "")}
    assert (agents / "nowiki" / "nowiki-wiki").resolve() == (root / "nowiki").resolve()
    assert (root / "nowiki" / "CLAUDE.md").is_file() and (root / "nowiki" / "wiki").is_dir()
    assert "nowiki" not in acts(plan(root, agents, skip=["nowiki"]))


def test_old_link_and_empty_wiki_make_room(dirs):
    root, agents = dirs
    f = agent(agents, "kd", {"wiki/a.md": "# A\n"})
    root.mkdir(); (root / "kd").symlink_to(f / "kd-wiki")        # linked the old way (init --vault)
    g = agent(agents, "fresh", {"wiki/b.md": "# B\n"})
    ensure_root(root, "fresh")                                    # the empty wiki a first `serve` makes
    assert acts(plan(root, agents)) == {"kd": ("move", ""), "fresh": ("move", "")}
    apply(root, plan(root, agents))
    assert not (root / "kd").is_symlink() and (root / "kd" / "wiki" / "a.md").is_file()
    assert (root / "fresh" / "wiki" / "b.md").is_file() and any((root / ".trash").iterdir())
    assert (g / "fresh-wiki").is_symlink()


def test_wiring_leaves_bad_or_disabled_settings_alone(dirs):
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    (f / ".mcp.json").write_text("{not json")
    (f / ".claude").mkdir(); (f / ".claude" / "settings.local.json").write_text(
        json.dumps({"disabledMcpjsonServers": ["agentknowledgehub"]}))
    notes = apply(root, plan(root, agents))[0]["changes"]
    assert (f / ".mcp.json").read_text() == "{not json"
    assert any("not valid JSON" in n for n in notes) and any("disabled" in n for n in notes)


def test_cli_dry_run_and_confirmation(dirs, capsys, monkeypatch):
    root, agents = dirs
    agent(agents, "alpha", {"wiki/x.md": "# X\n"})
    main(["install", "--root", str(root), "--agents-dir", str(agents), "--dry-run"])
    assert "dry run" in capsys.readouterr().out and not root.exists()
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit, match="--agents-dir"):
        main(["install", "--root", str(root)])
    with pytest.raises(SystemExit, match="--yes"):
        main(["install", "--root", str(root), "--agents-dir", str(agents)])
    assert not (agents / "alpha" / "alpha-wiki").is_symlink()
    main(["install", "--root", str(root), "--agents-dir", str(agents), "--yes"])
    assert (agents / "alpha" / "alpha-wiki").is_symlink() and "Restart each agent" in capsys.readouterr().out
