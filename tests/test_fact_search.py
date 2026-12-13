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


def test_strong_fact_comes_alone_and_cached_false_searches_pages(root):
    svc = MemoryService(root, "hivey")
    svc.write("wiki/notes/me.md", "# Me\n\nI have been gardening for twenty years and I am old enough to vote.\n")
    alone = svc.search("how old am I")
    assert alone.get("fact_first") and "hits" not in alone and alone["facts"][0]["value"] == "54"
    assert {r["page"] for r in alone["rows"]} >= {"wiki/notes/me.md"} and len(str(alone)) < 3000
    full = svc.search("how old am I", cached=False)
    assert not full.get("fact_first") and full["hits"] and full["facts"][0]["key"] == "user.age"


def test_facts_from_private_pages_are_shared_with_readers(root):
    other = MemoryService(root, "other")
    other.write("wiki/private/health.md", "# Health\n\nBlood type AB negative.\n")
    other.fact_record("user.blood-type", "AB negative", "wiki/private/health.md", "2026-12-01")
    assert ("other", "user.blood-type") in keys(MemoryService(root, "hivey").search("what is my blood type", scope="all"))


def test_a_close_but_different_fact_does_not_hide_pages(root):
    svc = MemoryService(root, "hivey")
    svc.write("wiki/family.md", "# Family\n\nMy wife Ana is 49 years old.\n")
    r = svc.search("what is my wife's age")
    assert not r.get("fact_first") and any("Ana" in (h.get("section") or h.get("text", "")) for h in r["hits"])
    svc.fact_record("user.blood-type", "AB negative", "chat", "2026-12-01")
    svc.write("wiki/ana.md", "# Ana\n\nAna's blood type is O positive.\n")
    r = svc.search("blood type of Ana")                         # a wrong fact close enough: the page still shows
    assert any(x["page"] == "wiki/ana.md" for x in r.get("rows", r.get("hits", [])))


def test_tables_report_true_counts_cuts_and_weak_matches(root, monkeypatch):
    from agentknowledgehub import service
    svc = MemoryService(root, "other")
    svc.table_add("aaa", [{"item": f"x{i}"} for i in range(5)])
    svc.table_add("contacts", [{"name": "Ana", "phone": "1"}])
    monkeypatch.setattr(service, "TABLE_SCAN", 3)
    r = svc.search("show me the aaa table")
    assert r["tables"][0]["table"] == "aaa" and r["tables"][0]["rows"] == 5 and r["tables_cut"] is True
    monkeypatch.setattr(service, "TABLE_SCAN", 20000)
    r = svc.search("what is the name of the tomato disease")
    assert [t["table"] for t in r["tables"]] == ["contacts"] and r["tables"][0]["weak"] and r["miss"] is True


@pytest.mark.parametrize("q", ["how do I open a jar", "what is the name of the tomato disease"])
def test_loose_matches_are_left_out(root, q):
    svc = MemoryService(root, "other")
    svc.fact_record("project.open-tasks", "3", "chat", "2026-12-01")
    svc.fact_record("user.name", "Jose", "chat", "2026-12-01")
    r = svc.search(q)
    assert r["facts"] == [] and r["miss"] is True


def test_fact_errors_never_fail_a_search(root, monkeypatch):
    from agentknowledgehub import service
    monkeypatch.setattr(service, "FACT_VECS", {})
    monkeypatch.setattr(service, "embed", lambda t: (_ for _ in ()).throw(RuntimeError("no model")))
    r = MemoryService(root, "hivey").search("tomatoes water")
    assert r["hits"] and r["facts"] == [] and "no model" in r["fact_error"]


def test_fact_vectors_are_reused_and_a_cut_is_reported(root, monkeypatch):
    from agentknowledgehub import service
    calls = []
    real = service.embed
    monkeypatch.setattr(service, "FACT_VECS", {})
    monkeypatch.setattr(service, "embed", lambda t: calls.append(len(t)) or real(t))
    svc = MemoryService(root, "hivey")
    svc._fact_hits("how old am I", ["hivey"])
    n = sum(calls)
    svc._fact_hits("how old am I", ["hivey"])
    assert sum(calls) - n == 1                                  # only the question, facts come from memory
    monkeypatch.setattr(service, "FACT_SCAN", 1)
    assert svc._fact_hits("how old am I", ["hivey"])[1] is True


def test_tables_are_searched_too(root):
    svc = MemoryService(root, "hivey")
    svc.table_add("proteins", [{"name": "KRAS", "target": "GTPase", "phase": 2},
                               {"name": "EGFR", "target": "kinase", "phase": 1}], key="name")
    r = svc.search("what phase is KRAS in")
    t = r["tables"][0]
    assert t["table"] == "proteins" and t["rows"] == 2 and t["matched_columns"] == ["phase"]
    assert [x["name"] for x in t["matching_rows"]] == ["KRAS"] and r["miss"] is False
    assert svc.search("which proteins are kinases")["tables"][0]["table"] == "proteins"
    assert svc.search("tomatoes water")["tables"] == []
    assert MemoryService(root, "other").search("what phase is KRAS in")["tables"] == []   # own tables only


def test_vector_cache_overflow_keeps_every_fact(root, monkeypatch):
    from agentknowledgehub import service
    monkeypatch.setattr(service, "FACT_VECS", {})
    monkeypatch.setattr(service, "FACT_VECS_MAX", 3)
    svc = MemoryService(root, "hivey")
    svc._fact_hits("how old am I", ["hivey"])
    svc.fact_record("user.city", "Lisbon", "chat", "2026-12-01")
    facts, _ = svc._fact_hits("how old am I", ["hivey"])
    assert facts and facts[0]["key"] == "user.age"
