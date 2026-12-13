"""Facts are found by memory_search: own facts in an own-scope search, readable agents' facts in a wide one."""
import json

import pytest

from agentknowledgehub.init import ensure_root
from agentknowledgehub.service import MemoryService


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "mem"
    for a in ("hivey", "other", "closed"):
        ensure_root(r, a)
    MemoryService(r, "hivey").write("wiki/notes/garden.md", "# Garden\n\nThe tomatoes need water every morning.\n")
    MemoryService(r, "hivey").fact_record("user.age", "54", "chat", "2026-12-13", "my age is 54")
    MemoryService(r, "hivey").fact_record("setup.agents-folder", "~/agents", "chat", "2026-12-11")
    MemoryService(r, "other").fact_record("user.city", "Barcelona", "chat", "2026-12-01")
    MemoryService(r, "closed").fact_record("user.salary", "secret", "chat", "2026-12-01")
    (r / ".index" / "acl.json").write_text(json.dumps({"other": {"read": ["hivey"]}}))
    return r


def keys(r):
    return [(f["ns"], f["key"]) for f in r["facts"]]


@pytest.mark.parametrize("q", ["what is my age", "how old am I", "what is my real age"])
def test_own_search_finds_a_fact(root, q):
    r = MemoryService(root, "hivey").search(q)
    assert ("hivey", "user.age") in keys(r)
    f = next(f for f in r["facts"] if f["key"] == "user.age")
    assert (f["value"], f["as_of"]) == ("54", "2026-12-13")
    assert r["miss"] is False


def test_fact_alone_is_not_a_miss_in_both_modes(root):
    svc = MemoryService(root, "other")                    # no pages at all, one fact
    for mode in ("full", "index"):
        r = svc.search("which city do I live in", mode=mode)
        assert ("other", "user.city") in keys(r) and r["miss"] is False


def test_unrelated_question_brings_no_fact(root):
    r = MemoryService(root, "hivey").search("tomatoes water")
    assert r["facts"] == [] and r["hits"]


def test_old_values_are_not_returned(root):
    svc = MemoryService(root, "hivey")
    svc.fact_record("user.age", "53", "old chat", "2025-12-13")                 # history, not current
    vals = [f["value"] for f in svc.search("how old am I")["facts"] if f["key"] == "user.age"]
    assert vals == ["54"]


def test_cache_only_answer_still_carries_facts(root, monkeypatch):
    svc = MemoryService(root, "hivey")
    svc.cache_save("how old am I", "54", ["wiki/notes/garden.md"])
    r = svc.search("how old am I")
    assert r.get("cache_only") and ("hivey", "user.age") in keys(r)


def test_own_scope_does_not_show_other_agents_facts(root):
    assert all(ns == "hivey" for ns, _ in keys(MemoryService(root, "hivey").search("where do I live, my city")))


def test_wide_search_shows_readable_facts_only(root):
    ks = keys(MemoryService(root, "hivey").search("which city do I live in", scope="all"))
    assert ("other", "user.city") in ks
    assert not any(ns == "closed" for ns, _ in ks)
    ks = keys(MemoryService(root, "hivey").search("what is my salary", scope="all"))
    assert ("closed", "user.salary") not in ks


def test_fact_list(root):
    svc = MemoryService(root, "hivey")
    svc.fact_record("user.age", "53", "old chat", "2025-12-13")
    r = svc.fact_list()
    assert [(f["key"], f["value"]) for f in r["facts"]] == [("setup.agents-folder", "~/agents"), ("user.age", "54")]
    assert [f["key"] for f in svc.fact_list("user.")["facts"]] == ["user.age"]
    assert svc.fact_list("nope.")["facts"] == []
