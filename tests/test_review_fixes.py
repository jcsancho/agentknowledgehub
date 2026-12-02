"""Regression tests for review findings: vault containing the root, malformed ACL, reserved/case-clashing names,
default wiki rules on a linked vault."""
import json
import pytest
from agentmemorymcp.init import ensure_root, link_vault
from agentmemorymcp.fleet import FleetMemory
from agentmemorymcp.service import MemoryService


def test_vault_containing_root_is_refused(tmp_path):
    root = tmp_path / "mem"
    ensure_root(root, "b")
    with pytest.raises(SystemExit):
        link_vault(root, "notes", tmp_path)


@pytest.mark.parametrize("acl", [{"b": ["a"]}, {"b": {"read": "abc"}}, {"b": {"read": [1, None]}}, ["b"]])
def test_malformed_acl_is_closed(tmp_path, acl):
    ensure_root(tmp_path, "a"); ensure_root(tmp_path, "b")
    (tmp_path / ".index" / "acl.json").write_text(json.dumps(acl))
    assert FleetMemory(tmp_path, "a")._allowed("b", "read") is False


def test_reserved_and_case_clash_names(tmp_path):
    with pytest.raises(SystemExit):
        ensure_root(tmp_path, "layout.json")
    ensure_root(tmp_path, "me")
    with pytest.raises(SystemExit):
        ensure_root(tmp_path, "Me")


def test_linked_vault_gets_default_rules(tmp_path):
    vault = tmp_path / "vault"; vault.mkdir(); (vault / "a.md").write_text("# A\n\nhello\n")
    link_vault(tmp_path / "mem", "notes", vault)
    r = MemoryService(tmp_path / "mem", "notes").wiki_rules()
    assert "Wiki rules" in r["claude_md"] and r.get("claude_md_default") is True
    assert not (vault / "CLAUDE.md").exists()
