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


def test_bad_settings_skip_before_anything_moves(dirs):
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    (f / ".mcp.json").write_text("{not json")
    g = agent(agents, "b", {"wiki/x.md": "# X\n"})
    (g / ".mcp.json").write_text(json.dumps({"mcpServers": []}))
    h = agent(agents, "c", {"wiki/x.md": "# X\n"})
    (h / ".claude").mkdir(); (h / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": []}))
    a = acts(plan(root, agents))
    assert a["a"] == ("skip", ".mcp.json is not valid JSON") and "shape" in a["b"][1] and "shape" in a["c"][1]
    assert (f / "a-wiki").is_dir() and not (f / "a-wiki").is_symlink()


def test_disabled_server_and_entries_of_others(dirs):
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    (f / ".claude").mkdir(); (f / ".claude" / "settings.local.json").write_text(
        json.dumps({"disabledMcpjsonServers": ["agentknowledgehub"]}))
    g = agent(agents, "b", {"wiki/x.md": "# X\n"})
    other = {"command": "uvx", "args": ["--from", "x", "agentknowledgehub", "serve", "--agent", "someone"]}
    (g / ".mcp.json").write_text(json.dumps({"mcpServers": {"agentknowledgehub": other}}))
    h = agent(agents, "c", {"wiki/x.md": "# X\n"})                    # the README's manual snippet, same agent
    mine = {"command": "uvx", "args": ["--from", "git+https://github.com/jcsancho/agentknowledgehub",
                                       "agentknowledgehub", "serve", "--agent", "c", "--root", str(root)]}
    (h / ".mcp.json").write_text(json.dumps({"mcpServers": {"agentknowledgehub": mine}}))
    rows = plan(root, agents)
    assert acts(rows)["b"][0] == "skip" and "another agent" in acts(rows)["b"][1]
    rows = {r["agent"]: r for r in apply(root, rows)}
    assert any("disabled" in n for n in rows["a"]["changes"])
    assert json.loads((h / ".mcp.json").read_text())["mcpServers"]["agentknowledgehub"] == mine
    assert MARK in (h / "CLAUDE.md").read_text() and (h / ".claude" / "settings.local.json").is_file()
    assert (g / "b-wiki").is_dir() and not (g / "b-wiki").is_symlink()


def test_rerun_repairs_and_failures_exit_nonzero(dirs, monkeypatch):
    root, agents = dirs
    agent(agents, "t", {"p.md": "# P\n"})
    apply(root, plan(root, agents))
    (root / "layout.json").write_text("{}")                          # as if the move stopped before this step
    assert acts(plan(root, agents)) == {"t": ("done", "")}
    apply(root, plan(root, agents))
    assert json.loads((root / "layout.json").read_text()) == {"t": {"pages": "."}}
    (root / "layout.json").write_text("{bad")
    with pytest.raises(SystemExit, match="layout.json"):
        plan(root, agents)
    (root / "layout.json").write_text("{}")
    agent(agents, "u", {"wiki/x.md": "# X\n"})
    import agentknowledgehub.install as inst
    monkeypatch.setattr(inst, "wire", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(SystemExit, match="failed"):
        main(["install", "--root", str(root), "--agents-dir", str(agents), "--yes"])


def test_failed_copy_leaves_source_and_rerun_works(dirs, monkeypatch):
    import os
    import shutil
    import agentknowledgehub.install as inst
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    root.mkdir()
    real_rename, real_copy = os.rename, shutil.copytree
    def cross_disk(src, dst):
        if Path(src) == f / "a-wiki":
            raise OSError(18, "cross-device link")
        real_rename(src, dst)
    def half_copy(src, dst, **kw):
        Path(dst).mkdir(); raise OSError(28, "no space")
    monkeypatch.setattr(inst.os, "rename", cross_disk)
    monkeypatch.setattr(inst.shutil, "copytree", half_copy)
    assert apply(root, plan(root, agents))[0]["changes"][0].startswith("FAILED")
    assert (f / "a-wiki" / "wiki" / "x.md").is_file() and not (root / ".install-a").exists()
    (root / ".install-a").mkdir()                                    # a leftover from an older failed run
    monkeypatch.setattr(inst.shutil, "copytree", real_copy)
    assert "server added" in apply(root, plan(root, agents))[0]["changes"][0]
    assert (f / "a-wiki").is_symlink() and (root / "a" / "wiki" / "x.md").is_file()


def test_odd_folders_are_skipped(dirs, tmp_path):
    root, agents = dirs
    agent(agents, "foo.json", {"wiki/x.md": "# X\n"})
    cx = agents / "codex"; cx.mkdir(parents=True); (cx / "AGENTS.md").write_text("# codex\n")
    (cx / "codex-wiki" / "wiki").mkdir(parents=True)
    d = agent(agents, "dangling")
    (d / "dangling-wiki").symlink_to(tmp_path / "nowhere")
    r = agent(agents, "rel", {"wiki/x.md": "# X\n"})
    (tmp_path / "src.md").write_text("# Src\n")
    (r / "rel-wiki" / "wiki" / "n.md").symlink_to(Path("../../../../src.md"))
    ok = agent(agents, "zed", {"wiki/x.md": "# X\n", "wiki/inner.md": "# I\n"})
    (ok / "zed-wiki" / "wiki" / "same.md").symlink_to(Path("inner.md"))      # a link inside the wiki is fine
    a = acts(plan(root, agents, create_missing=True))
    assert a["foo.json"][0] == "skip" and a["codex"][1].startswith("Codex") and "not a folder" in a["dangling"][1]
    assert a["rel"][1].startswith("wiki/n.md") and a["zed"] == ("move", "")


def test_relative_root_gives_working_links(dirs, monkeypatch):
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    monkeypatch.chdir(root.parent)
    apply(Path("mem"), plan(Path("mem"), agents))
    assert (f / "a-wiki" / "wiki" / "x.md").is_file()
    assert str(root.resolve()) in (f / "CLAUDE.md").read_text()


def test_one_failure_does_not_stop_the_rest(dirs, monkeypatch):
    root, agents = dirs
    agent(agents, "a", {"wiki/x.md": "# X\n"})
    agent(agents, "b", {"wiki/x.md": "# X\n"})
    import agentknowledgehub.install as inst
    real = inst.wire
    monkeypatch.setattr(inst, "wire", lambda r, f, n, w: (_ for _ in ()).throw(OSError("disk full")) if n == "a"
                        else real(r, f, n, w))
    rows = {r["agent"]: r for r in apply(root, plan(root, agents))}
    assert rows["a"]["changes"][0].startswith("FAILED") and "server added" in rows["b"]["changes"][0]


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


def test_entry_names_the_folder_and_files_keep_their_mode(dirs):
    import os
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    (f / ".mcp.json").write_text(json.dumps({"mcpServers": {"o": {"command": "x", "env": {"TOKEN": "t"}}}}))
    os.chmod(f / ".mcp.json", 0o600)
    apply(root, plan(root, agents))
    assert (f / ".mcp.json").stat().st_mode & 0o777 == 0o600
    args = json.loads((f / ".mcp.json").read_text())["mcpServers"]["agentknowledgehub"]["args"]
    assert args[-2:] == ["--root", str(root.resolve())]


def test_copied_wiki_whose_source_cannot_be_removed(dirs, monkeypatch):
    import os
    import shutil
    import agentknowledgehub.install as inst
    root, agents = dirs
    f = agent(agents, "a", {"wiki/x.md": "# X\n"})
    root.mkdir()
    real_rename, real_rmtree = os.rename, shutil.rmtree
    monkeypatch.setattr(inst.os, "rename", lambda s, d: (_ for _ in ()).throw(OSError(18, "xdev"))
                        if Path(s) == f / "a-wiki" and Path(d).parent != f else real_rename(s, d))
    monkeypatch.setattr(inst.shutil, "rmtree", lambda p, **kw: (_ for _ in ()).throw(PermissionError("ro"))
                        if Path(p) == f / "a-wiki" else real_rmtree(p, **kw))
    changes = apply(root, plan(root, agents))[0]["changes"]
    assert "server added" in changes[0] and (f / "a-wiki").is_symlink()
    assert (root / "a" / "wiki" / "x.md").is_file() and any(p.name.startswith(".a-wiki-leftover") for p in f.iterdir())


def test_unknown_names_in_only_or_skip_are_refused(dirs):
    root, agents = dirs
    agent(agents, "alpha", {"wiki/x.md": "# X\n"})
    with pytest.raises(SystemExit, match="alpah"):
        plan(root, agents, skip=["alpah"])
    with pytest.raises(SystemExit, match="nobody"):
        plan(root, agents, only=["nobody"])
