"""Regression tests for review findings: vault containing the root, malformed ACL, reserved/case-clashing names,
default wiki rules on a linked vault."""
import json
import pytest
from agentknowledgehub.init import ensure_root, link_vault
from agentknowledgehub.fleet import FleetMemory
from agentknowledgehub.service import MemoryService, Denied


def test_vault_containing_root_is_refused(tmp_path):
    root = tmp_path / "mem"
    ensure_root(root, "b")
    with pytest.raises(SystemExit):
        link_vault(root, "notes", tmp_path)


@pytest.mark.parametrize("acl", [{"b": ["a"]}, {"b": {"read": "abc"}}, {"b": {"read": "a"}}, ["b"]])
def test_malformed_acl_is_closed(tmp_path, acl):
    ensure_root(tmp_path, "a"); ensure_root(tmp_path, "b")
    (tmp_path / ".index" / "acl.json").write_text(json.dumps(acl))
    assert FleetMemory(tmp_path, "a")._allowed("b", "read") is False


def test_reserved_name_refused(tmp_path):
    with pytest.raises(SystemExit):
        ensure_root(tmp_path, "layout.json")


def test_case_clash_name_refused(tmp_path):
    ensure_root(tmp_path, "me")
    with pytest.raises(SystemExit):
        ensure_root(tmp_path, "Me")


def test_case_clash_check_is_by_name_not_filesystem(tmp_path):
    # passes the same on case-sensitive (Linux) and case-insensitive (macOS) filesystems
    from agentknowledgehub.init import _check_name
    (tmp_path / "me").mkdir()
    with pytest.raises(SystemExit):
        _check_name(tmp_path, "ME")
    _check_name(tmp_path, "me")


def test_linked_vault_gets_default_rules(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / "a.md").write_text("# A\n\nhello\n")
    link_vault(tmp_path / "mem", "notes", vault)
    r = MemoryService(tmp_path / "mem", "notes").wiki_rules()
    assert "Wiki rules" in r["claude_md"] and r.get("claude_md_default") is True
    assert not (vault / "CLAUDE.md").exists()


def test_get_checks_acl_before_reading(tmp_path, monkeypatch):
    ensure_root(tmp_path, "a"); ensure_root(tmp_path, "b")
    MemoryService(tmp_path, "b").write("wiki/notes/x.md", "# X\n\nsecret\n")
    s = MemoryService(tmp_path, "a")
    def boom(*a, **k):
        raise AssertionError("read another agent's page before the ACL check")
    monkeypatch.setattr(s, "_page_text", boom)
    with pytest.raises(Denied):
        s.get("b:wiki/notes/x.md")


def test_link_vault_case_clash_leaves_nothing(tmp_path):
    root = tmp_path / "mem"; ensure_root(root, "me")
    vault = tmp_path / "vault"; vault.mkdir()
    with pytest.raises(SystemExit):
        link_vault(root, "ME", vault)
    assert sorted(p.name for p in root.iterdir()) == [".index", ".persona", "me"]


def test_invalid_acl_json_is_closed(tmp_path):
    ensure_root(tmp_path, "a"); ensure_root(tmp_path, "b")
    (tmp_path / ".index" / "acl.json").write_text("{bad")
    assert FleetMemory(tmp_path, "a")._allowed("b", "read") is False
