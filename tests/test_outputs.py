"""Every tool publishes what it returns, and the published form carries exactly the result."""
import asyncio
import json

import pytest

pytest.importorskip("fastembed")
pytest.importorskip("mcp")

from agentknowledgehub.init import ensure_root  # noqa: E402
from agentknowledgehub.server import build  # noqa: E402
from agentknowledgehub.service import MemoryService  # noqa: E402


class Tools:
    """Calls tools as a client does and checks each result against the tool's published schema."""

    def __init__(self, root, agent="me"):
        self.mcp = build(root, agent=agent)
        self.schemas = {t.name: t.output_schema for t in asyncio.run(self.mcp.list_tools())}
        self.called = set()

    def __call__(self, name, **args):
        r = asyncio.run(self.mcp.call_tool(name, args))
        sent, schema = r.structured_content, self.schemas[name]
        assert sent is not None, name
        if set(sent) == {"result"}:                                   # a list: one text block per item
            assert sent["result"] == [json.loads(c.text) for c in r.content]
        else:
            assert sent == json.loads(r.content[0].text)
        self.declared(name, sent, schema, schema.get("$defs", {}))
        self.called.add(name)
        return sent

    def declared(self, where, value, schema, defs):
        schema = defs[schema["$ref"].rsplit("/", 1)[1]] if "$ref" in schema else schema
        if "anyOf" in schema:
            schema = next((s for s in schema["anyOf"] if s.get("type") != "null"), {}) if value is not None else {}
            return self.declared(where, value, schema, defs)
        if isinstance(value, list):
            for v in value:
                self.declared(where + "[]", v, schema.get("items", {}), defs)
        elif isinstance(value, dict) and "properties" in schema:
            assert set(value) <= set(schema["properties"]), f"{where}: not in outputs.py"
            for k, v in value.items():
                self.declared(f"{where}.{k}", v, schema["properties"][k], defs)


def test_every_tool_result_matches_its_schema(tmp_path):
    for a in ("me", "you"):
        ensure_root(tmp_path, a)
    (tmp_path / ".index").mkdir(exist_ok=True)
    (tmp_path / ".index" / "acl.json").write_text(json.dumps({a: {"read": ["*"], "propose": ["*"]} for a in ("me", "you")}))
    t, you = Tools(tmp_path), Tools(tmp_path, "you")
    t("whoami"); t("persona_get"); t("soul_get"); t("wiki_rules"); t("rule_list"); t("table_list"); t("memory_pending")
    page = "# Heron\n\n## Results\n\nThe Heron router reached 81.5% on Tidepool.\n\nIt ran for nine days. Café.\n\n[[gone]]\n"
    t("memory_write", page="wiki/notes/heron.md", text=page)
    t("index_update", page="heron", line="- [[heron]] — router")
    t("log_append", entry="## [2026-12-17] ingest | Heron")
    t("wiki_list")
    assert t("wiki_check")["broken_links"]

    # search: passages, short rows, tables, then a fact first, a cached answer alone, an outdated answer
    q = "What did the Heron router reach on Tidepool?"
    t("table_add", table="routers", key="name", rows=[{"name": "Heron", "score": 81.5, "ok": True, "x": None}, {"name": "Wren"}])
    assert t("table_query", table="routers", limit=1)["more"]
    t("table_query", table="routers", where={"name": "heron"})
    t("table_list")
    r = t("memory_search", query=q)
    assert r["hits"] and r["tables"] and "asked_before" in r
    assert t("memory_search", query=q, mode="index")["rows"]
    t("memory_get", ref=t("memory_search", query=q, mode="index")["rows"][0]["ref"])
    t("memory_get", ref="wiki/notes/heron.md")
    assert t("memory_search", query="zzz qqq", scope="you")["miss"]
    t("cache_lookup", question=q)
    t("cache_save", question=q, answer="81.5%", pages=["wiki/notes/heron.md"])
    assert t("memory_search", query=q)["cache_only"]
    assert t("cache_lookup", question=q)["candidates"]
    t("page_patch", page="heron", old="nine days", new="ten days")
    assert t("memory_search", query=q)["outdated"]
    for value, day in (("53", "2025-01-01"), ("54", "2026-01-01")):
        t("fact_record", key="user.age", value=value, source="user", as_of=day, quote="q")
    assert t("memory_search", query="user age")["fact_first"]
    assert len(t("fact_current", key="user.age")["history"]) == 2
    assert t("fact_current", key="none")["current"] is None
    t("fact_list")

    a = t("rule_add", text="Always cite the source of a number.", source="user")
    assert t("rule_add", text="Always cite the source of a number.", source="user")["status"] == "duplicate"
    b = t("rule_add", text="Always cite the source of every number.", source="user", supersedes=[a["id"]])
    assert b["superseded"] == [a["id"]]
    assert t("rule_add", text="Always cite the source of each number used.", source="user", supersedes=[a["id"]])["conflicts"]
    assert any(r["superseded_by"] for r in t("rule_list", include_superseded=True)["result"])

    t("source_list"); t("source_add", path="a.md", text="one"); t("source_add", path="a.md", text="one")
    assert t("source_add", path="b.md", text="one")["same_content_as"]
    (tmp_path / "me" / "raw" / "c.pdf").write_bytes(b"\xff\xfe\x00")
    assert t("source_get", path="c.pdf")["binary"]
    t("source_get", path="a.md"); t("source_list")

    for accept in (True, False):
        you("memory_propose", target="me", page="wiki/notes/wren.md", text="# Wren\n\nhi\n")
        t("memory_review", proposal_id=t("memory_pending")["result"][0]["id"], accept=accept)
    t("persona_propose", target="user", claim="Likes short answers.", evidence="said so")
    t("table_remove", table="routers", where={"name": "Wren"})
    t("table_remove", table="routers", all_rows=True)
    assert t.called | you.called == set(t.schemas)


def test_rare_search_keys_still_reach_the_caller(tmp_path, monkeypatch):
    ensure_root(tmp_path, "me")
    extra = {"facts": [], "tables": [], "facts_cut": True, "tables_cut": True, "fact_error": "X: y"}
    monkeypatch.setattr(MemoryService, "_extras", lambda *a: dict(extra))
    monkeypatch.setattr(MemoryService, "_building", staticmethod(lambda r: {"vectors_building": ["me"], "vector_errors": {"me": "e"}}))
    r = asyncio.run(build(tmp_path, agent="me").call_tool("memory_search", {"query": "heron"}))
    assert r.structured_content == json.loads(r.content[0].text)
    assert {*extra, "vectors_building", "vector_errors"} <= set(r.structured_content)
