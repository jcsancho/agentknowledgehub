"""sync: share all own wikis in one repo, pull them as read-only <prefix><wiki> copies, on a launchd timer."""
import json
import plistlib
import subprocess

import pytest

from agentknowledgehub import share as share_mod
from agentknowledgehub import sync
from agentknowledgehub.cli import main
from agentknowledgehub.init import ensure_root
from agentknowledgehub.share import MANIFEST, SHARE_MANIFEST, export_wiki, import_wiki, share_all

from test_share import fake_gh, home  # noqa: F401  (fixtures)


@pytest.fixture
def bare(tmp_path):
    b = tmp_path / "share.git"
    subprocess.run(["git", "init", "-q", "--bare", str(b)], check=True)
    return b


@pytest.fixture
def other(tmp_path):
    root = tmp_path / "hers"
    v = ensure_root(root, "alyssa")
    (v / "wiki" / "mine.md").write_text("# Mine\n\nAlyssa's own page.\n")
    return root


@pytest.fixture(autouse=True)
def no_launchctl(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "_launchctl", lambda *a: calls.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setenv("AGENTKNOWLEDGEHUB_LAUNCHAGENTS", str(tmp_path / "LaunchAgents"))
    return calls


def tree(bare):
    return subprocess.run(["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "HEAD"],
                          capture_output=True, text=True).stdout.split()


def test_parse_every():
    assert [sync.parse_every(x) for x in ("15m", "1h", "2h", "1d")] == [900, 3600, 7200, 86400]
    for bad in ("1m", "15", "1w", "h", "-1h"):
        with pytest.raises(SystemExit):
            sync.parse_every(bad)


def test_share_all_pushes_own_wikis_without_private_pages(home, tmp_path, bare):
    ensure_root(home, "second")
    friend = tmp_path / "friend-export"
    export_wiki(home, "me", friend)
    import_wiki(home, "bob-me", str(friend))              # imported: never passed on
    r = share_all(home, repo=str(bare))
    assert r["agents"] == ["me", "second"] and r["committed"]
    t = tree(bare)
    assert SHARE_MANIFEST in t and "wikis/me/wiki/notes/heron.md" in t
    assert not any("budget" in p or "diary" in p or "facts.jsonl" in p or "bob-me" in p or "persona" in p
                   or p == "acl.json" for p in t)
    assert not share_all(home, repo=str(bare))["committed"]   # no change, no commit


def test_share_all_refuses_a_backup_folder(home, fake_gh):
    share_mod.backup(home)
    (share_mod.repos_dir(home) / "knowledge-share").mkdir(exist_ok=True)
    (share_mod.repos_dir(home) / "knowledge-share" / "agentknowledgehub-backup.json").write_text("{}")
    with pytest.raises(SystemExit, match="holds no earlier share"):
        share_mod.export_shared(home, share_mod.repos_dir(home) / "knowledge-share")


def test_pull_creates_prefixed_readonly_copies_and_grants_read(home, other, bare):
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["created"] == ["jose-me"] and not r["skipped"]
    pages = other / "jose-me" / "wiki"
    assert (pages / "notes" / "heron.md").is_file()
    assert not (pages / "notes" / "budget.md").exists() and not (pages / "Private").exists()
    assert json.loads((other / ".index" / "acl.json").read_text())["jose-me"] == {"read": ["*"]}
    assert (other / "alyssa" / "wiki" / "mine.md").is_file()


def test_pull_only_reimports_what_changed(home, other, bare, monkeypatch):
    ensure_root(home, "second")
    share_all(home, repo=str(bare))
    sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    again = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert again["created"] == again["updated"] == []

    (home / "me" / "wiki" / "notes" / "heron.md").write_text("# Heron\n\nNow 90%.\n")
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["updated"] == ["jose-me"] and r["created"] == []
    assert "90%" in (other / "jose-me" / "wiki" / "notes" / "heron.md").read_text()


def test_pull_never_touches_a_wiki_it_did_not_make(home, other, bare):
    v = ensure_root(other, "jose-me")                     # her own wiki with the same name
    (v / "wiki" / "keep.md").write_text("# Keep\n\nhers\n")
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["created"] == [] and r["skipped"] and "not made by this sync" in r["skipped"][0]
    assert (v / "wiki" / "keep.md").read_text() == "# Keep\n\nhers\n"
    acl = other / ".index" / "acl.json"
    assert not acl.exists() or "jose-me" not in json.loads(acl.read_text())


def test_pull_keeps_acl_entries_and_wikis_gone_upstream(home, other, bare):
    ensure_root(home, "second")
    share_all(home, repo=str(bare))
    (other / ".index").mkdir(exist_ok=True)
    (other / ".index" / "acl.json").write_text(json.dumps({"jose-me": {"read": ["alyssa"]}}))
    sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    acl = json.loads((other / ".index" / "acl.json").read_text())
    assert acl["jose-me"] == {"read": ["alyssa"]} and acl["jose-second"] == {"read": ["*"]}

    share_mod.wiki_delete(home, "second", yes=True)
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["gone_upstream"] == ["jose-second"] and (other / "jose-second").is_dir()


def test_cli_sync_user_pulls_as_user_prefix_and_sets_timer(home, other, bare, no_launchctl, monkeypatch, capsys):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    share_all(home, repo=str(bare))
    monkeypatch.setattr(sync, "resolve", lambda who: (f"file://{bare}", f"{who}-"))
    main(["sync", "jcsancho", "--root", str(other), "--every", "2h", "--no-index"])
    out = capsys.readouterr().out
    assert "pulled jcsancho-<wiki>: 1 new" in out and "timer set: every 2h" in out
    assert (other / "jcsancho-me" / "wiki" / "notes" / "heron.md").is_file()
    s = sync.load_settings(other)
    assert s["every"] == "2h" and s["pulls"]["jcsancho-"]["from"] == f"file://{bare}" and "push" not in s
    pl = plistlib.loads(sync.plist_path().read_bytes())
    assert pl["StartInterval"] == 7200 and pl["ProgramArguments"][-4:] == ["sync", "--run", "--root",
                                                                             str(other.resolve())]
    assert any(c[0] == "bootstrap" for c in no_launchctl)
    assert sync.load_state(other)["last_ok"]

    main(["sync", "--root", str(other), "--status"])
    out = capsys.readouterr().out
    assert "every 2h" in out and "as jcsancho-<wiki>" in out
    main(["sync", "--root", str(other), "--off"])
    assert not sync.plist_path().exists() and sync.load_settings(other) == {}


def test_cli_sync_url_with_prefix(home, other, bare, monkeypatch, capsys):
    share_all(home, repo=str(bare))
    main(["sync", f"file://{bare}", "--prefix", "jose-", "--root", str(other), "--no-index", "--no-timer"])
    assert (other / "jose-me").is_dir() and "no timer set" in capsys.readouterr().out


def test_cli_prefix_is_required_for_a_url_without_owner(other, bare):
    with pytest.raises(SystemExit, match="prefix"):
        main(["sync", f"file://{bare}", "--root", str(other), "--every", "1h"])


def test_resolve_user_name_tries_ssh_then_https(monkeypatch):
    tried = []
    monkeypatch.setattr(sync, "_reachable", lambda url: tried.append(url) or url.startswith("https"))
    assert sync.resolve("jcsancho") == ("https://github.com/jcsancho/knowledge-share.git", "jcsancho-")
    assert tried[0] == "git@github.com:jcsancho/knowledge-share.git"
    assert sync.resolve("git@github.com:bob/knowledge-share.git")[1] == "bob-"
    monkeypatch.setattr(sync, "_reachable", lambda url: False)
    with pytest.raises(SystemExit, match="accept the invite"):
        sync.resolve("nobody")


def test_cli_share_all_invites_and_sync_every_backs_up(home, fake_gh, monkeypatch, capsys):
    remotes, calls = fake_gh
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    main(["share", "--root", str(home), "--with", "alyssaaa11"])
    assert "invited (read-only): alyssaaa11" in capsys.readouterr().out
    invites = [c for c in calls if c[0] == "api"]
    assert len(invites) == 1 and invites[0][3] == "repos/me/knowledge-share/collaborators/alyssaaa11"
    main(["sync", "--root", str(home), "--every", "15m"])
    assert "timer set: every 15m" in capsys.readouterr().out
    assert (remotes / "knowledge-backup.git").is_dir() and (remotes / "knowledge-share.git").is_dir()
    calls.clear()
    r = sync.run(home)                                      # a timer tick: no invite, nothing new to commit
    assert not r["errors"] and not r["share"]["committed"] and not any(c[0] == "api" for c in calls)


def test_cli_share_one_wiki_still_works(home, fake_gh, capsys):
    remotes, _ = fake_gh
    main(["share", "--root", str(home), "--agent", "me"])
    assert (remotes / "me-knowledge.git").is_dir()


def test_install_sets_up_github_or_says_how(home, tmp_path, fake_gh, monkeypatch, capsys):
    from agentknowledgehub import cli
    remotes, _ = fake_gh
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    cli._github(home, "1h")
    out = capsys.readouterr().out
    assert "timer set: every 1h" in out and (remotes / "knowledge-share.git").is_dir()
    assert sync.load_settings(home)["push"]
    monkeypatch.setattr(share_mod, "_gh", lambda *a: subprocess.CompletedProcess(a, 1, "", "no"))
    cli._github(home, "1h")
    assert "GitHub backup not set up" in capsys.readouterr().out


def test_failed_first_sync_sets_no_timer(other, tmp_path, monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    with pytest.raises(SystemExit, match="no timer was set"):
        main(["sync", str(tmp_path / "nowhere"), "--prefix", "jose-", "--root", str(other),
              "--every", "1h", "--no-index"])
    assert not sync.plist_path().exists()


def test_run_skips_when_another_run_holds_the_lock(home):
    import fcntl
    (home / ".index").mkdir(exist_ok=True)
    with open(home / ".index" / "sync.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert "still running" in sync.run(home)["skipped"]


def test_failed_update_is_retried_even_after_more_upstream_changes(home, other, bare, monkeypatch):
    ensure_root(home, "second")
    share_all(home, repo=str(bare))
    sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    (home / "me" / "wiki" / "notes" / "heron.md").write_text("# Heron\n\nv2\n")
    share_all(home, repo=str(bare))
    real = share_mod.import_wiki

    def boom(root, agent, source, replace=False):
        raise SystemExit("boom")
    monkeypatch.setattr(share_mod, "import_wiki", boom)
    assert sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)["failed"]
    monkeypatch.setattr(share_mod, "import_wiki", real)
    (home / "second" / "wiki" / "x.md").write_text("# X\n\nnew\n")
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert sorted(r["updated"]) == ["jose-me", "jose-second"]
    assert "v2" in (other / "jose-me" / "wiki" / "notes" / "heron.md").read_text()


def test_invalid_acl_stops_before_anything_is_pulled(home, other, bare):
    share_all(home, repo=str(bare))
    (other / ".index").mkdir(exist_ok=True)
    (other / ".index" / "acl.json").write_text("{bad")
    with pytest.raises(SystemExit, match="acl.json"):
        sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert not (other / "jose-me").exists()
    (other / ".index" / "acl.json").write_text("{}")
    assert sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)["created"] == ["jose-me"]
    assert json.loads((other / ".index" / "acl.json").read_text())["jose-me"] == {"read": ["*"]}


def test_a_new_source_with_the_same_prefix_is_fetched(home, other, bare, tmp_path):
    share_all(home, repo=str(bare))
    sync.pull(other, f"file://{bare}", "j-", ["*"], index=False)
    root2 = tmp_path / "bob"
    ensure_root(root2, "bobwiki")
    bare2 = tmp_path / "b2.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare2)], check=True)
    share_all(root2, repo=str(bare2))
    r = sync.pull(other, f"file://{bare2}", "j-", ["*"], index=False)
    assert r["created"] == ["j-bobwiki"] and (other / "j-me").is_dir()   # the old copy is kept, not replaced


def test_a_wiki_imported_by_hand_is_never_replaced(home, other, bare, tmp_path):
    export_wiki(home, "me", tmp_path / "exp")
    import_wiki(other, "jose-me", str(tmp_path / "exp"))
    (other / "jose-me" / "wiki" / "local.md").write_text("# Local\n\nmine\n")
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["skipped"] and (other / "jose-me" / "wiki" / "local.md").is_file()


def test_wikis_restored_from_your_backup_are_shared_but_pulled_ones_are_not(home, other, bare, tmp_path):
    out = tmp_path / "bk"
    share_mod.export_all(home, out)
    new = tmp_path / "new"
    share_mod.import_all(new, str(out))
    assert share_mod.own_wikis(new) == ["me"]
    share_all(home, repo=str(bare))
    sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    export_wiki(home, "me", tmp_path / "exp")
    import_wiki(other, "hand-me", str(tmp_path / "exp"))
    assert share_mod.own_wikis(other) == ["alyssa"]
    # her backup, restored on a new Mac: Jose's copies stay foreign and keep being updated by her sync
    share_mod.export_all(other, tmp_path / "her-bk")
    newer = tmp_path / "newer"
    share_mod.import_all(newer, str(tmp_path / "her-bk"))
    assert share_mod.own_wikis(newer) == ["alyssa"]
    (home / "me" / "wiki" / "notes" / "heron.md").write_text("# Heron\n\nv3\n")
    share_all(home, repo=str(bare))
    r = sync.pull(newer, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["updated"] == ["jose-me"] and not r["skipped"]


def test_a_copy_reverted_upstream_after_a_partial_failure_is_fixed(home, other, bare, monkeypatch):
    ensure_root(home, "second")
    heron = home / "me" / "wiki" / "notes" / "heron.md"
    share_all(home, repo=str(bare))
    sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    first = heron.read_text()
    heron.write_text("# Heron\n\nB\n")
    (home / "second" / "wiki" / "x.md").write_text("# X\n\nB\n")
    share_all(home, repo=str(bare))
    real = share_mod.import_wiki

    def half(root, agent, source, replace=False):
        if agent == "jose-second":
            raise OSError("disk full")
        return real(root, agent, source, replace)
    monkeypatch.setattr(share_mod, "import_wiki", half)
    sync.save_settings(other, {"every": "1h", "pull": {"from": f"file://{bare}", "prefix": "jose-"}})
    r = sync.run(other, index=False)
    assert r["errors"] and "disk full" in r["errors"][0] and "last_ok" not in sync.load_state(other)
    monkeypatch.setattr(share_mod, "import_wiki", real)
    heron.write_text(first)                                 # upstream goes back
    share_all(home, repo=str(bare))
    r = sync.run(other, index=False)
    assert not r["errors"] and sorted(r["pulls"]["jose-"]["updated"]) == ["jose-me", "jose-second"]
    assert (other / "jose-me" / "wiki" / "notes" / "heron.md").read_text() == first


def test_cli_pull_options_need_a_name(other):
    for args in (["--prefix", "jose-"], ["--readable-by", "a"]):
        with pytest.raises(SystemExit, match="GitHub name"):
            main(["sync", "--root", str(other), *args])
    assert sync.load_settings(other) == {}


def test_a_copy_that_fails_after_the_swap_or_in_indexing_is_retried(home, other, bare, monkeypatch):
    from agentknowledgehub import fleet
    from agentknowledgehub.service import MemoryService
    share_all(home, repo=str(bare))
    real_db = MemoryService._db

    def locked(self):
        if self.agent == "jose-me":
            raise OSError("database is locked")
        return real_db(self)
    monkeypatch.setattr(MemoryService, "_db", locked)
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["failed"] and (other / "jose-me" / ".sync-from").is_file()
    monkeypatch.setattr(MemoryService, "_db", real_db)

    heron = home / "me" / "wiki" / "notes" / "heron.md"
    heron.write_text("# Heron\n\nB\n")
    share_all(home, repo=str(bare))
    monkeypatch.setattr(fleet.Index, "build", lambda self, *a, **k: (_ for _ in ()).throw(OSError("model download failed")))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=True)
    assert any("index" in m for m in r["failed"]) and not r["skipped"]
    monkeypatch.undo()
    heron.write_text("# Heron\n\nC\n")
    share_all(home, repo=str(bare))
    r = sync.pull(other, f"file://{bare}", "jose-", ["*"], index=False)
    assert r["updated"] == ["jose-me"] and not r["failed"]
    assert "C" in (other / "jose-me" / "wiki" / "notes" / "heron.md").read_text()


def test_install_keeps_the_interval_you_chose(home, fake_gh, monkeypatch, capsys):
    from agentknowledgehub import cli
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    sync.save_settings(home, {"every": "1d", "push": True})
    cli._github(home, None)
    assert sync.load_settings(home)["every"] == "1d"
    assert plistlib.loads(sync.plist_path().read_bytes())["StartInterval"] == 86400


def test_every_alone_on_a_pulling_machine_only_changes_the_interval(home, other, bare, monkeypatch, capsys):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    share_all(home, repo=str(bare))
    main(["sync", f"file://{bare}", "--prefix", "jose-", "--root", str(other), "--no-index"])
    main(["sync", "--every", "2h", "--root", str(other), "--no-index"])
    s = sync.load_settings(other)
    assert s["every"] == "2h" and "push" not in s and "not shared" in capsys.readouterr().out


def test_share_on_a_pulling_machine_adds_sharing_but_no_backup(home, fake_gh, monkeypatch):
    remotes, calls = fake_gh
    sync.save_settings(home, {"every": "1h", "pulls": {}})
    main(["share", "--root", str(home), "--repo", "my-share"])
    assert sync.load_settings(home)["push"] == {"backup": False, "share_repo": "my-share"}
    r = sync.run(home)
    assert "backup" not in r and r["share"]["remote"].endswith("my-share.git")
    assert not (remotes / "knowledge-backup.git").exists()


def test_a_failed_new_pull_is_not_kept(home, other, bare, tmp_path, monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    with pytest.raises(SystemExit, match="nothing was saved"):
        main(["sync", str(tmp_path / "typo"), "--prefix", "typo-", "--root", str(other), "--no-index"])
    assert sync.load_settings(other) == {}
    share_all(home, repo=str(bare))
    main(["sync", f"file://{bare}", "--prefix", "good-", "--root", str(other), "--no-index"])
    assert list(sync.load_settings(other)["pulls"]) == ["good-"]


def test_cron_line_is_quoted_and_absolute(tmp_path, monkeypatch):
    monkeypatch.setattr(sync.sys, "platform", "linux")
    monkeypatch.setattr(sync, "run", lambda root, index=True: {"errors": []})
    monkeypatch.chdir(tmp_path)
    r = sync.setup("rel mem", "15m", push=True)
    assert f"--root '{(tmp_path / 'rel mem').resolve()}'" in r["cron"]


def test_off_macos_sync_runs_once_and_gives_a_cron_line(home, other, bare, monkeypatch, capsys):
    monkeypatch.setattr(sync.sys, "platform", "linux")
    share_all(home, repo=str(bare))
    main(["sync", f"file://{bare}", "--prefix", "jose-", "--root", str(other), "--no-index"])
    out = capsys.readouterr().out
    assert "cron line" in out and "sync --run" in out and (other / "jose-me").is_dir()


def test_install_checks_the_interval_before_moving_anything(tmp_path):
    agents = tmp_path / "agents"
    (agents / "a" / "a-wiki").mkdir(parents=True)
    (agents / "a" / "CLAUDE.md").write_text("# a\n")
    with pytest.raises(SystemExit, match="bad interval"):
        main(["install", "--root", str(tmp_path / "mem"), "--agents-dir", str(agents), "--yes", "--every", "1m"])
    assert (agents / "a" / "a-wiki").is_dir() and not (agents / "a" / "a-wiki").is_symlink()


def test_a_new_pull_with_one_failed_copy_is_kept_and_retried(home, other, bare, monkeypatch, capsys):
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    ensure_root(home, "second")
    share_all(home, repo=str(bare))
    real = share_mod.import_wiki

    def half(root, agent, source, replace=False):
        if agent == "a-second":
            raise OSError("disk full")
        return real(root, agent, source, replace)
    monkeypatch.setattr(share_mod, "import_wiki", half)
    main(["sync", f"file://{bare}", "--prefix", "a-", "--root", str(other), "--no-index"])
    out = capsys.readouterr().out
    assert "disk full" in out and "timer set" in out and "a-" in sync.load_settings(other)["pulls"]


def test_status_tells_backup_and_sharing_apart(home, capsys):
    sync.save_settings(home, {"every": "1h", "push": {"backup": False}})
    main(["sync", "--status", "--root", str(home)])
    out = capsys.readouterr().out
    assert "your backup: off" in out and "sharing your wikis: on" in out


def test_a_busy_lock_saves_nothing(other, tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "run", lambda root, index=True: {"skipped": "an earlier sync is still running"})
    with pytest.raises(SystemExit, match="nothing was saved"):
        sync.setup(other, "1h", pull_from=(str(tmp_path / "x"), "x-"))
    assert sync.load_settings(other) == {}


def test_invite_on_a_personal_repo_falls_back_to_a_normal_invite(home, fake_gh, monkeypatch, capsys):
    remotes, calls = fake_gh
    inner = share_mod._gh

    def gh(*args):
        if args[0] == "api" and "permission=pull" in args:
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "gh: Cannot assign alyssaaa11 permission of read "
                                                            "(Validation Failed)")
        return inner(*args)
    monkeypatch.setattr(share_mod, "_gh", gh)
    main(["share", "--root", str(home), "--with", "alyssaaa11"])
    out = capsys.readouterr().out
    assert "invited: alyssaaa11" in out and "can also push" in out
    assert calls[-1] == ("api", "-X", "PUT", "repos/me/knowledge-share/collaborators/alyssaaa11")
