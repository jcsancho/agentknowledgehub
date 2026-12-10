"""export / import: private pages stay home, exports refresh in place, imports never clobber a local wiki."""
import json
import subprocess
from pathlib import Path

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


def test_top_level_private_page_does_not_drop_unrelated_lines(tmp_path):
    root = tmp_path / "mem"
    v = ensure_root(root, "me")
    (v / "wiki" / "todo.md").write_text("---\nprivate: true\n---\n# Todo\n")
    (v / "wiki" / "plan.md").write_text("# Plan\n")
    (v / "index.md").write_text("# Index\n\n- [[plan]] the todo list for May\n- [[todo]] mine\n")
    export_wiki(root, "me", tmp_path / "out")
    idx = (tmp_path / "out" / "index.md").read_text()
    assert "[[plan]] the todo list" in idx and "[[todo]]" not in idx


def test_share_folder_never_switches_to_full(home, tmp_path):
    out = tmp_path / "share"
    export_wiki(home, "me", out)
    with pytest.raises(SystemExit):
        export_wiki(home, "me", out, full=True)
    out2 = tmp_path / "backup"
    export_wiki(home, "me", out2, full=True)
    with pytest.raises(SystemExit):
        export_wiki(home, "me", out2)


# ---------- list, delete ----------
from agentknowledgehub import share as share_mod  # noqa: E402
from agentknowledgehub.share import wiki_delete, wiki_list  # noqa: E402


def test_list_shows_kinds_without_creating_anything(home, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_text("# A\n")
    link_vault(home, "notes", vault)
    export_wiki(home, "me", tmp_path / "out")
    import_wiki(home, "alice", str(tmp_path / "out"))
    rows = {r["name"]: r for r in wiki_list(home)}
    assert rows["me"]["kind"] == "own" and rows["me"]["pages"] == 4
    assert rows["notes"]["kind"].startswith("linked folder") and rows["alice"]["kind"].startswith("imported from 'me'")
    assert wiki_list(tmp_path / "nothing") == [] and not (tmp_path / "nothing").exists()


def test_delete_needs_yes_moves_to_trash_and_clears_index(home, tmp_path):
    export_wiki(home, "me", tmp_path / "out", full=True)
    import_wiki(home, "alice", str(tmp_path / "out"))
    (home / ".index" / "alice.db").write_text("x")
    MemoryService(home, "alice")._seen_before("What is in Alice's wiki?")         # puts a row in the question log
    (home / ".index" / "acl.json").write_text(json.dumps({"alice": {"read": ["me"]}}))
    with pytest.raises(SystemExit):
        wiki_delete(home, "alice")
    assert (home / "alice").is_dir()
    r = wiki_delete(home, "alice", yes=True)
    assert not (home / "alice").exists() and (home / ".trash").is_dir() and r["trash"]
    assert not (home / ".index" / "alice.db").exists()
    assert MemoryService(home, "me").fact_current("router.score")["current"]      # other wikis keep their facts
    con = MemoryService(home, "me")._db()
    assert con.execute("select count(*) from fact where ns = 'alice'").fetchone()[0] == 0
    assert con.execute("select count(*) from asked where ns = 'alice'").fetchone()[0] == 0
    con.close()
    assert r["still_named_in"] == [str(home / ".index" / "acl.json")]
    with pytest.raises(SystemExit):
        wiki_delete(home, "alice", yes=True)                              # gone
    with pytest.raises(SystemExit):
        wiki_delete(home, "../etc", yes=True)


def test_delete_linked_vault_keeps_its_files(home, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_text("# A\n")
    link_vault(home, "notes", vault)
    r = wiki_delete(home, "notes", yes=True)
    assert r["linked"] and not (home / "notes").exists() and (vault / "a.md").read_text() == "# A\n"
    assert "notes" not in json.loads((home / "layout.json").read_text())


# ---------- backup, share (gh replaced; pushes go to a local bare repo) ----------
@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    remotes, calls = tmp_path / "remotes", []
    remotes.mkdir()

    def gh(*args):
        calls.append(args)
        ok = lambda out="": subprocess.CompletedProcess(args, 0, out, "")
        name = args[2] if len(args) > 2 else ""
        bare = remotes / (name.split("/")[-1] + ".git")
        if args[:2] == ("auth", "status"):
            return ok()
        if args[:2] == ("repo", "view"):
            if not bare.exists():
                return subprocess.CompletedProcess(args, 1, "", "not found")
            return ok(json.dumps({"nameWithOwner": f"me/{bare.stem}", "visibility": "PRIVATE", "url": f"file://{bare}"}))
        if args[:2] == ("repo", "create"):
            assert "--private" in args
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            src = args[args.index("--source") + 1]
            subprocess.run(["git", "-C", src, "remote", "add", "origin", f"file://{bare}"], check=True)
            return ok()
        if args[0] == "api":
            return ok()
        raise AssertionError(args)

    monkeypatch.setattr(share_mod, "_gh", gh)
    return remotes, calls


def test_backup_creates_private_repo_pushes_and_restores(home, tmp_path, fake_gh, capsys):
    remotes, calls = fake_gh
    (home / ".persona" / "agents" / "me" / "SOUL.md").write_text("# me\n- Mission: test\n")
    main(["backup", "--root", str(home), "--agent", "me"])
    assert any(c[:2] == ("repo", "create") and "me-knowledge-backup" in c for c in calls)
    assert "restore on a new machine: agentknowledgehub import" in capsys.readouterr().out
    bare = remotes / "me-knowledge-backup.git"
    log = subprocess.run(["git", "-C", str(bare), "log", "--oneline"], capture_output=True, text=True).stdout
    assert len(log.splitlines()) == 1
    main(["backup", "--root", str(home), "--agent", "me"])                 # nothing changed: no new commit
    assert "no changes since last time" in capsys.readouterr().out
    new = tmp_path / "newmachine"
    import_wiki(new, "me", f"file://{bare}")
    assert (new / "me" / "wiki" / "Private" / "diary.md").is_file()
    assert MemoryService(new, "me").fact_current("router.score")["current"]["value"] == "81.5%"
    assert "Mission: test" in (new / ".persona" / "agents" / "me" / "SOUL.md").read_text()


def test_backup_refuses_public_repo(home, fake_gh, monkeypatch):
    real = share_mod._gh
    def gh(*args):
        if args[:2] == ("repo", "view"):
            return subprocess.CompletedProcess(args, 0, json.dumps({"nameWithOwner": "me/x", "visibility": "PUBLIC",
                                                                    "url": "https://github.com/me/x"}), "")
        return real(*args)
    monkeypatch.setattr(share_mod, "_gh", gh)
    with pytest.raises(SystemExit, match="not private"):
        share_mod.backup(home, "me", "x")


def test_share_leaves_private_out_and_invites_read_only(home, fake_gh):
    remotes, calls = fake_gh
    r = share_mod.share(home, "me", users=["bob"])
    assert ("api", "-X", "PUT", "repos/me/me-knowledge/collaborators/bob", "-f", "permission=pull") in calls
    clone = subprocess.run(["git", "-C", str(remotes / "me-knowledge.git"), "ls-tree", "-r", "--name-only", "HEAD"],
                           capture_output=True, text=True).stdout
    assert "wiki/notes/heron.md" in clone and "diary" not in clone and "budget" not in clone
    assert r["invited"] == ["bob"]
    with pytest.raises(SystemExit):
        share_mod.share(home, "me", users=["bad/name"])


def test_share_to_plain_git_url(home, tmp_path):
    bare = tmp_path / "plain.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    r = share_mod.share(home, "me", repo=str(bare))
    assert r["remote"] == str(bare) and r["committed"]


@pytest.mark.parametrize("repo", ["--help", "-x/y", "a/-b"])
def test_repo_names_that_look_like_options_are_refused(home, fake_gh, repo):
    with pytest.raises(SystemExit, match="bad repo name"):
        share_mod.backup(home, "me", repo)


# ---------- whole-memory backup ----------
def test_backup_everything_and_restore_on_new_machine(home, tmp_path, fake_gh, capsys):
    remotes, calls = fake_gh
    v = ensure_root(home, "coding")
    (v / "wiki" / "notes" / "kestrel.md").write_text("# Kestrel\n\nThe Kestrel cache cut latency by 40 ms.\n")
    MemoryService(home, "coding").fact_record("cache.ms", "40", "wiki/notes/kestrel.md", "2026-12-02")
    (home / ".persona" / "user" / "PERSONA.md").write_text("# About me\n- Name: Test User\n")
    (home / ".index" / "acl.json").write_text(json.dumps({"coding": {"read": ["me"]}}))
    (home / ".index" / "tokens.json").write_text(json.dumps({"secret-token": "me"}))
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "idea.md").write_text("# Idea\n")
    link_vault(home, "notes", vault)

    (home / ".persona" / "agents" / "me" / "SOUL.md").write_text("# me\n- Mission: remember routers\n")
    main(["backup", "--root", str(home)])
    assert any(c[:2] == ("repo", "create") and "knowledge-backup" in c for c in calls)
    out = capsys.readouterr().out
    assert "backup of 3 wikis (coding, me, notes)" in out and "agentknowledgehub import file://" in out
    bare = remotes / "knowledge-backup.git"
    tree = subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "HEAD"],
                          capture_output=True, text=True).stdout
    assert "wikis/me/wiki/Private/diary.md" in tree and "wikis/notes/wiki/idea.md" in tree
    assert "acl.json" in tree and "persona/user/PERSONA.md" in tree and "tokens" not in tree

    new = tmp_path / "newmachine"
    ensure_root(new, "me")                                         # a fresh install: empty "me" wiki, template profile
    main(["import", f"file://{bare}", "--root", str(new), "--no-index"])
    assert "restored 3 wikis" in capsys.readouterr().out
    assert MemoryService(new, "me").fact_current("router.score")["current"]["value"] == "81.5%"
    assert MemoryService(new, "coding").fact_current("cache.ms")["current"]["value"] == "40"
    assert (new / "notes" / "wiki" / "idea.md").is_file() and not (new / "notes").is_symlink()
    assert "Test User" in (new / ".persona" / "user" / "PERSONA.md").read_text()
    assert "remember routers" in (new / ".persona" / "agents" / "me" / "SOUL.md").read_text()
    assert json.loads((new / ".index" / "acl.json").read_text()) == {"coding": {"read": ["me"]}}
    assert not (new / ".index" / "tokens.json").exists()


def test_backup_everything_drops_deleted_wikis(home, fake_gh):
    ensure_root(home, "old")
    share_mod.backup(home)
    wiki_delete(home, "old", yes=True)
    r = share_mod.backup(home)
    assert r["agents"] == ["me"] and not (Path(r["folder"]) / "wikis" / "old").exists()


def test_restore_everything_refuses_clashes_before_touching_anything(home, tmp_path):
    out = tmp_path / "all"
    share_mod.export_all(home, out)
    other = tmp_path / "other"
    ensure_root(other, "me")
    (other / "me" / "wiki" / "mine.md").write_text("# Mine\n")
    with pytest.raises(SystemExit, match="already exist"):
        share_mod.import_all(other, str(out))
    assert (other / "me" / "wiki" / "mine.md").is_file()
    with pytest.raises(SystemExit, match="not a whole-memory backup"):
        share_mod.import_all(other, str(tmp_path / "share"))


def test_full_export_keeps_every_other_file(tmp_path):
    root = tmp_path / "mem"
    ensure_root(root, "a")
    v = root / "a"
    (v / "index.md").unlink(); (v / "log.md").unlink()
    (v / "wiki" / "index.md").write_text("# Index\n")                  # index kept inside wiki/
    (v / "wiki" / "p.md").write_text("# P\n")
    (v / "wiki" / "chart.png").write_bytes(b"\x89PNG")
    (v / "workflow").mkdir(); (v / "workflow" / "flow.json").write_text("{}")
    vault = tmp_path / "vault"; vault.mkdir()                           # a vault with no wiki/ folder
    (vault / "note.md").write_text("# Note\n"); (vault / "pic.svg").write_text("<svg/>")
    link_vault(root, "v", vault)
    for ag in ("a", "v"):
        export_wiki(root, ag, tmp_path / f"out-{ag}", full=True)
        import_wiki(tmp_path / "mem2", ag, str(tmp_path / f"out-{ag}"))
    back = tmp_path / "mem2" / "a"
    assert (back / "wiki" / "chart.png").read_bytes() == b"\x89PNG" and (back / "workflow" / "flow.json").is_file()
    assert (back / "wiki" / "index.md").is_file() and not (back / "index.md").exists()
    assert (tmp_path / "mem2" / "v" / "wiki" / "pic.svg").is_file()
    (v / "wiki" / "chart.png").unlink()                                  # deleted files leave the next backup
    export_wiki(root, "a", tmp_path / "out-a", full=True)
    assert not (tmp_path / "out-a" / "files" / "wiki" / "chart.png").exists()
    import_wiki(tmp_path / "mem3", "a", str(tmp_path / "out-a"))
    assert not (tmp_path / "mem3" / "a" / "wiki" / "chart.png").exists()
    (v / "SOUL.md").write_text("my own file\n")                        # the wiki's own SOUL.md, not the agent's
    (root / ".persona" / "agents" / "a" / "SOUL.md").write_text("# a\nMission: test\n")
    export_wiki(root, "a", tmp_path / "out-s", full=True)
    import_wiki(tmp_path / "mem4", "a", str(tmp_path / "out-s"))
    assert (tmp_path / "mem4" / "a" / "SOUL.md").read_text() == "my own file\n"
    assert "Mission: test" in (tmp_path / "mem4" / ".persona" / "agents" / "a" / "SOUL.md").read_text()
    evil = tmp_path / "evil"; evil.mkdir(); (evil / MANIFEST).write_text(json.dumps({"format": 1}))
    secret = tmp_path / "secret"; secret.mkdir(); (secret / "private.txt").write_text("x")
    (evil / "files").symlink_to(secret)
    import_wiki(tmp_path / "mem5", "e", str(evil))
    assert not (tmp_path / "mem5" / "e" / "private.txt").exists()
    share = export_wiki(root, "a", tmp_path / "share")                  # a share stays pages only
    assert not (tmp_path / "share" / "files").exists() and "files" not in share


def test_full_export_follows_a_linked_pages_folder_and_pages_win(tmp_path):
    root = tmp_path / "mem"
    ensure_root(root, "a")
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "p.md").write_text("# P\n"); (outside / "img.png").write_bytes(b"png")
    import shutil
    shutil.rmtree(root / "a" / "wiki"); (root / "a" / "wiki").symlink_to(outside)
    r = export_wiki(root, "a", tmp_path / "out", full=True)
    assert r["files"] == 1 and (tmp_path / "out" / "files" / "wiki" / "img.png").is_file()
    ensure_root(root, "n")
    (root / "n" / "notes").mkdir(); (root / "n" / "notes" / "p.md").write_text("# REAL PAGE\n")
    (root / "n" / "wiki" / "p.md").write_text("OTHER FILE\n")
    (root / "layout.json").write_text(json.dumps({"n": {"pages": "notes"}}))
    export_wiki(root, "n", tmp_path / "out-n", full=True)
    import_wiki(tmp_path / "mem2", "n", str(tmp_path / "out-n"))
    assert (tmp_path / "mem2" / "n" / "wiki" / "p.md").read_text() == "# REAL PAGE\n"
