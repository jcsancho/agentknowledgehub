"""export / import: private pages stay home, exports refresh in place, imports never clobber a local wiki."""
import json
import subprocess

import pytest

from agentknowledgehub.cli import main
from agentknowledgehub.init import ensure_root, link_vault
from agentknowledgehub.service import MemoryService
from agentknowledgehub.share import MANIFEST, export_wiki, import_wiki


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "mem"
    v = ensure_root(root, "me")
    w = v / "wiki"
    (w / "notes" / "heron.md").write_text("# Heron\n\nThe Heron router reached 81.5% on Tidepool.\n")
    (w / "notes" / "budget.md").write_text("---\nprivate: true\n---\n# Budget\n\nOsprey budget is 12k.\n")
    (w / "Private").mkdir()
    (w / "Private" / "diary.md").write_text("# Diary\n\nSecret Wren note.\n")
    (w / "rules").mkdir()
    (w / "rules" / "rule-7.md").write_text("---\nrule_id: 7\nsource: s\ncreated: 2026-01-01T00:00:00\nvalid_to: "
                                           "2026-02-01T00:00:00\nsuperseded_by: 8\nsupport: 1\n---\n# Rule 7\n\nOld.\n")
    (v / "index.md").write_text("# Index\n\n- [[heron]] router\n- [[budget]] money\n- [[diary|my diary]]\n")
    (v / "log.md").write_text("# Log\n\n## [2026-12-01] write | wiki/notes/budget.md\n## [2026-12-01] write | heron\n")
    (v / "raw" / "paper.md").write_text("source text\n")
    MemoryService(root, "me").fact_record("router.score", "81.5%", "wiki/notes/heron.md", "2026-12-01")
    return root


def files(d):
    return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and ".git" not in p.parts)


def test_export_leaves_private_pages_and_their_links_out(home, tmp_path):
    out = tmp_path / "share"
    r = export_wiki(home, "me", out)
    assert files(out) == ["CLAUDE.md", MANIFEST, "index.md", "log.md", "raw/paper.md", "wiki/notes/heron.md"]
    assert r["pages"] == 1 and r["left_out"] == 3 and r["facts"] == 0
    assert "budget" not in (out / "index.md").read_text() and "diary" not in (out / "index.md").read_text()
    assert "[[heron]]" in (out / "index.md").read_text()
    assert "budget" not in (out / "log.md").read_text() and "heron" in (out / "log.md").read_text()


def test_export_all_keeps_everything_and_facts(home, tmp_path):
    out = tmp_path / "backup"
    r = export_wiki(home, "me", out, full=True)
    assert {"wiki/notes/budget.md", "wiki/Private/diary.md", "wiki/rules/rule-7.md", "facts.jsonl"} <= set(files(out))
    fact = json.loads((out / "facts.jsonl").read_text())
    assert r["facts"] == 1 and fact["key"] == "router.score" and fact["value"] == "81.5%"


def test_reexport_refreshes_and_keeps_git(home, tmp_path):
    out = tmp_path / "share"
    out.mkdir()
    (out / ".git").mkdir()
    (out / "README.md").write_text("my repo\n")
    export_wiki(home, "me", out)
    (home / "me" / "wiki" / "notes" / "heron.md").unlink()
    export_wiki(home, "me", out)
    assert not (out / "wiki" / "notes" / "heron.md").exists()
    assert (out / ".git").is_dir() and (out / "README.md").read_text() == "my repo\n"


def test_export_refuses_unsafe_folders(home, tmp_path):
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "thesis.docx").write_text("x")
    with pytest.raises(SystemExit):
        export_wiki(home, "me", tmp_path / "busy")
    with pytest.raises(SystemExit):
        export_wiki(home, "me", home / "out")
    with pytest.raises(SystemExit):
        export_wiki(home, "me", tmp_path)                    # contains the memory folder


def test_export_vault_without_wiki_folder(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "idea.md").write_text("# Idea\n\nKestrel cache.\n")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "app.json").write_text("{}")
    link_vault(tmp_path / "mem", "notes", vault)
    out = tmp_path / "share"
    export_wiki(tmp_path / "mem", "notes", out)
    assert "wiki/idea.md" in files(out) and not any(".obsidian" in f for f in files(out))


def test_import_adds_a_separate_wiki_and_facts(home, tmp_path):
    out = tmp_path / "backup"
    export_wiki(home, "me", out, full=True)
    (out / "wiki" / "link.md").symlink_to("/etc/hosts")
    friend = tmp_path / "friend"
    ensure_root(friend, "bob")
    r = import_wiki(friend, "alice", str(out))
    assert r["pages"] == 4 and r["facts"] == 1 and r["from"] == "me" and not r["warning"]
    assert [x["id"] for x in MemoryService(friend, "alice").rules(include_superseded=True)] == [7]
    assert (friend / "alice" / "wiki" / "notes" / "heron.md").is_file()
    assert not (friend / "alice" / "wiki" / "link.md").exists()          # symlinks are not copied
    assert MemoryService(friend, "alice").fact_current("router.score")["current"]["value"] == "81.5%"
    assert (friend / "bob" / "wiki").is_dir()                            # the local wiki is untouched


def test_import_never_overwrites_a_local_wiki(home, tmp_path):
    out = tmp_path / "share"
    export_wiki(home, "me", out)
    with pytest.raises(SystemExit):
        import_wiki(home, "me", str(out), replace=True)                  # a wiki that was not imported
    import_wiki(home, "alice", str(out))
    with pytest.raises(SystemExit):
        import_wiki(home, "alice", str(out))                             # needs --replace
    (home / "me" / "wiki" / "notes" / "new.md").write_text("# New\n\nPlover.\n")
    export_wiki(home, "me", out)
    import_wiki(home, "alice", str(out), replace=True)
    assert (home / "alice" / "wiki" / "notes" / "new.md").is_file()
    with pytest.raises(SystemExit):
        import_wiki(home, "bob", str(tmp_path))                          # not an export


def test_import_from_git_url_and_cli(home, tmp_path, capsys):
    out = tmp_path / "share"
    main(["export", "--root", str(home), "--agent", "me", "--out", str(out)])
    git = lambda *a: subprocess.run(["git", "-C", str(out), *a], check=True, capture_output=True)
    git("init", "-q"); git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "export")
    friend = tmp_path / "friend"
    main(["import", f"file://{out}", "--root", str(friend), "--agent", "alice", "--no-index"])
    assert (friend / "alice" / "wiki" / "notes" / "heron.md").is_file()
    assert '"alice": {"read"' in capsys.readouterr().out
