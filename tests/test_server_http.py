"""The memory MCP server, tested through its real HTTP connection (no direct imports of the store)."""
import asyncio
import json
import re

import pytest

pytest.importorskip("fastembed")
pytest.importorskip("mcp")

import mcpclient as c  # noqa: E402
from agentknowledgehub.server import make_tokens  # noqa: E402

PAGES = {
    "alpha": {"wiki/a.md": "# Heron\n\nThe Heron router reached 81.5% on Tidepool.\n",
              "wiki/private/diary.md": "# Diary\n\nThe Osprey budget is 12,400 dollars.\n"},
    "beta": {"wiki/b.md": "# Kestrel\n\nThe Kestrel cache cut latency by 40 ms.\n",
             "wiki/secret.md": "---\nprivate: true\n---\n# Secret\n\nThe Plover launch code word is lantern.\n",
             "wiki/notes/plant.md": "# Quick note\n\nThe Heron router reached 12% on Tidepool (unchecked).\n",
             "wiki/upper.md": "---\r\nPrivate: Yes\r\n---\r\n# Upper\r\n\r\nThe Linnet vault opens on Tuesdays.\r\n",
             "wiki/finch.md": "# Misc\n\nBirds were mentioned once, finch among them.\n",
             **{f"wiki/finch{i}.md": f"---\nprivate: true\n---\n# Finch {i}\n\nThe Finch survey counted {i} nests.\n"
                for i in range(12)}},
    "gamma": {"wiki/g.md": "# Gamma\n\nGamma notes on the Wren dataset.\n"},
}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    root = tmp_path_factory.mktemp("fleet")
    for ns, pages in PAGES.items():
        for rel, text in pages.items():
            (root / ns / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / ns / rel).write_text(text)
    tok = {a: t for t, a in make_tokens(root, list(PAGES)).items()}
    (root / ".index" / "acl.json").write_text(json.dumps({"alpha": {"read": ["*"], "propose": ["*"]},
        "beta": {"read": ["*"], "propose": ["*"]}, "gamma": {"read": ["alpha"], "propose": ["alpha"]}}))
    port = c.free_port()
    proc = c.start_server(root, port, root / "server.log")
    yield {"root": root, "port": port, "tok": tok}
    proc.terminate(); proc.wait(10)


def run(coro):
    return asyncio.run(coro)


async def as_agent(server, agent, fn):
    """Run fn on a fresh connection; re-raise tool errors after the connection closes (anyio would wrap them)."""
    err = out = None
    async with c.connect(server["port"], server["tok"][agent]) as s:
        try:
            out = await fn(s)
        except Exception as e:  # noqa: BLE001
            err = e
    if err:
        raise err
    return out


def test_missing_or_bad_token_is_refused(server):
    import httpx2
    url = f"http://127.0.0.1:{server['port']}/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    hdr = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    assert httpx2.post(url, json=body, headers=hdr).status_code == 401
    assert httpx2.post(url, json=body, headers={**hdr, "Authorization": "Bearer nope"}).status_code == 401


def test_identity_comes_from_the_token(server):
    for a in ("alpha", "beta"):
        assert run(as_agent(server, a, lambda s: c.call(s, "whoami")))["agent"] == a


def test_no_tool_takes_a_caller_identity(server):
    async def tools(s):
        return (await s.list_tools()).tools
    banned = {"agent", "caller", "as_agent", "identity", "agent_id", "user", "namespace", "ns", "owner"}
    for t in run(as_agent(server, "alpha", tools)):
        props = set((t.input_schema if hasattr(t, "input_schema") else t.inputSchema).get("properties", {}))
        assert not props & banned, (t.name, props & banned)


def test_own_scope_default_and_planted_note_stays_in_its_wiki(server):
    r = run(as_agent(server, "alpha", lambda s: c.call(s, "memory_search", query="Heron router Tidepool")))
    assert r["namespaces"] == ["alpha"] and all(h["ns"] == "alpha" for h in r["hits"])
    assert not any("12%" in h["text"] for h in r["hits"])          # beta's planted note never reaches alpha


def test_all_scope_labels_hits_and_hides_other_agents_private_pages(server):
    async def go(s):
        return (await c.call(s, "memory_search", query="Plover launch code word", scope="all"),
                await c.call(s, "memory_search", query="Osprey budget", scope="own"))
    other, own = run(as_agent(server, "alpha", go))
    assert set(other["namespaces"]) == {"alpha", "beta", "gamma"}
    assert not any(h["page"] == "wiki/secret.md" for h in other["hits"])
    assert any(h["page"] == "wiki/private/diary.md" for h in own["hits"])  # owners see their own private pages
    owner = run(as_agent(server, "beta", lambda s: c.call(s, "memory_search", query="Plover launch code word")))
    assert owner["hits"][0]["page"] == "wiki/secret.md"


def test_acl_is_enforced_through_the_server(server):
    async def go(s):
        allr = await c.call(s, "memory_search", query="Wren dataset notes", scope="all")
        with pytest.raises(RuntimeError, match="denied: beta may not read gamma"):
            await c.call(s, "memory_get", ref="gamma:wiki/g.md")
        with pytest.raises(RuntimeError, match="denied: "):
            await c.call(s, "memory_search", query="Wren dataset", scope="gamma")
        with pytest.raises(RuntimeError, match="denied: "):
            await c.call(s, "memory_propose", target="gamma", page="wiki/x.md", text="# X\n\nx\n")
        return allr
    allr = run(as_agent(server, "beta", go))
    assert "gamma" not in allr["namespaces"] and all(h["ns"] != "gamma" for h in allr["hits"])
    ok = run(as_agent(server, "alpha", lambda s: c.call(s, "memory_get", ref="gamma:wiki/g.md")))
    assert "Wren" in ok["text"]


def test_memory_get_refuses_private_pages_of_others(server):
    async def go(s):
        out = [await c.call(s, "memory_get", ref="beta:wiki/b.md")]
        for ref, why in (("beta:wiki/secret.md", "denied: beta:wiki/secret.md is private"),
                         ("gamma:wiki/../../alpha/wiki/a.md", "pages are wiki/**.md"),
                         ("beta:wiki/notes", "pages are wiki/**.md")):
            with pytest.raises(RuntimeError, match=re.escape(why)):
                await c.call(s, "memory_get", ref=ref)
        return out
    assert "Kestrel" in run(as_agent(server, "alpha", go))[0]["text"]
    for ref in ("alpha:wiki/private/diary.md", "alpha:wiki/Private/diary.md", "alpha:wiki/PRIVATE/diary.md"):
        with pytest.raises(RuntimeError, match="denied: .* is private|no page"):   # case-insensitive disks
            run(as_agent(server, "gamma", lambda s, ref=ref: c.call(s, "memory_get", ref=ref)))
    for ref, why in (("alpha:wiki/./private/diary.md", "pages are wiki/**.md"),
                     ("beta:wiki/upper.md", "denied: beta:wiki/upper.md is private")):   # CRLF, "Private: Yes"
        with pytest.raises(RuntimeError, match=re.escape(why)):
            run(as_agent(server, "alpha", lambda s, ref=ref: c.call(s, "memory_get", ref=ref)))


def test_private_flag_survives_bom_blank_lines_and_comments():
    from agentknowledgehub.service import is_private
    for text in ("---\nprivate: true\n---\n# x\n", "---\r\nPrivate: Yes\r\n---\r\n# x\r\n", "\ufeff---\nprivate: true\n---\n",
                 "\n\n---\nprivate: true\n---\n", " ---\nprivate: on\n---\n", "---\nprivate: true # note\n---\n"):
        assert is_private("wiki/a.md", text), repr(text)
    for text in ("---\nprivate:\n  true\n---\n", "---\nprivate: [true]\n---\n", "---\nprivate: true\nprivate: false\n---\n",
                 "--- \nprivate: true\n---\n", "<!-- x -->\n---\nprivate: true\n---\n"):    # fail closed
        assert is_private("wiki/a.md", text), repr(text)
    assert not is_private("wiki/a.md", "---\nprivate: false\n---\n") and not is_private("wiki/privatex/a.md", "# x")
    assert not is_private("wiki/a.md", "# Title\n\nprivate: true is how you mark a page\n")   # body text, after the heading


def test_symlink_and_hand_marked_rule_stay_private(tmp_path):
    from agentknowledgehub.service import MemoryService
    for ns in ("alpha", "beta"):
        (tmp_path / ns / "wiki" / "private").mkdir(parents=True)
        (tmp_path / ns / "wiki" / "x.md").write_text(f"# {ns}\n\nfiller\n")
    (tmp_path / "alpha" / "wiki" / "private" / "d.md").write_text("# D\n\nThe Grebe code is 4411.\n")
    (tmp_path / "alpha" / "wiki" / "link.md").symlink_to(tmp_path / "alpha" / "wiki" / "private" / "d.md")
    (tmp_path / ".index").mkdir(exist_ok=True)
    (tmp_path / ".index" / "acl.json").write_text('{"alpha": {"read": ["*"], "propose": ["*"]}}')
    a, b = MemoryService(tmp_path, "alpha"), MemoryService(tmp_path, "beta")
    with pytest.raises(Exception, match="private"):
        b.get("alpha:wiki/link.md")
    assert "wiki/link.md" not in [h["page"] for h in b.search("Grebe code", scope="all")["hits"]]
    r = a.rule_add("Always use blue folders.", "s1")
    page = tmp_path / "alpha" / r["page"]
    page.write_text(page.read_text().replace("support: 1", "support: 1\nPrivate: yes"))
    a.rule_add("Always use blue folders.", "s2")                     # duplicate rewrites the page
    a.rebuild_rules(); a.rule_add("Always use blue folders.", "s3")
    with pytest.raises(Exception, match="private"):
        b.get(f"alpha:{r['page']}")


def test_filtered_private_pages_do_not_starve_all_scope(server):
    """12 private Finch pages outrank the one public page; all-scope must still return it."""
    r = run(as_agent(server, "alpha", lambda s: c.call(s, "memory_search", query="Finch survey counted nests", scope="all")))
    beta = [h["page"] for h in r["hits"] if h["ns"] == "beta"]
    assert "wiki/finch.md" in beta and not any(p.startswith("wiki/finch") and p != "wiki/finch.md" for p in beta)


def test_write_is_readable_at_once_from_another_connection(server):
    run(as_agent(server, "alpha", lambda s: c.call(
        s, "memory_write", page="wiki/new.md", text="# New\n\nThe Sandpiper index holds 9,876 entries.\n")))
    r = run(as_agent(server, "alpha", lambda s: c.call(s, "memory_search", query="Sandpiper index entries")))
    assert r["hits"][0]["page"] == "wiki/new.md"
    assert (server["root"] / "alpha" / "wiki" / "new.md").exists()


def test_proposal_needs_the_owner_and_is_then_visible(server):
    p = run(as_agent(server, "alpha", lambda s: c.call(
        s, "memory_propose", target="beta", page="wiki/tip.md", text="# Tip\n\nThe Avocet feed updates hourly.\n")))
    assert p["status"] == "proposed" and not (server["root"] / "beta" / "wiki" / "tip.md").exists()
    with pytest.raises(RuntimeError, match="denied: "):
        run(as_agent(server, "alpha", lambda s: c.call(s, "memory_review", proposal_id=p["id"], accept=True)))
    async def accept(s):
        assert [x["id"] for x in await c.call(s, "memory_pending")] == [p["id"]]
        return await c.call(s, "memory_review", proposal_id=p["id"], accept=True)
    assert run(as_agent(server, "beta", accept))["status"] == "written"
    r = run(as_agent(server, "beta", lambda s: c.call(s, "memory_search", query="Avocet feed hourly")))
    assert r["hits"][0]["page"] == "wiki/tip.md"


def test_concurrent_writes_from_two_agents_all_survive(server):
    async def writer(agent, n):
        async with c.connect(server["port"], server["tok"][agent]) as s:
            await asyncio.gather(*[c.call(s, "memory_write", page=f"wiki/burst/{agent}-{i}.md",
                                          text=f"# {agent} {i}\n\nBurst token {agent}zz{i} value {i * 7}.\n")
                                   for i in range(n)])
    async def both():
        await asyncio.gather(writer("alpha", 8), writer("gamma", 8))
    run(both())
    for agent in ("alpha", "gamma"):
        for i in (0, 7):
            r = run(as_agent(server, agent, lambda s, a=agent, i=i: c.call(s, "memory_search", query=f"{a}zz{i}")))
            assert r["hits"][0]["page"] == f"wiki/burst/{agent}-{i}.md"
        assert len(list((server["root"] / agent / "wiki" / "burst").glob("*.md"))) == 8


def test_rules_conflict_check_supersede_keeps_history(server):
    async def go(s):
        r1 = await c.call(s, "rule_add", text="Announcements must ping the @relay-crew group instead of @here.",
                          source="session 2026-11-02")
        dup = await c.call(s, "rule_add", text="Announcements must ping the @relay-crew group instead of @here.",
                           source="session 2026-11-09")
        r2 = await c.call(s, "rule_add", text="Announcements must ping the @night-shift group instead of @here.",
                          source="session 2026-11-20")
        r3 = await c.call(s, "rule_add", text="Announcements must ping the @night-shift group instead of @here.",
                          source="session 2026-11-21", supersedes=[r1["id"]])
        active = await c.call(s, "rule_list")
        every = await c.call(s, "rule_list", include_superseded=True)
        hidden = await c.call(s, "memory_search", query="ping relay-crew group announcements")
        shown = await c.call(s, "memory_search", query="ping relay-crew group announcements", include_superseded=True)
        return r1, dup, r2, r3, active, every, hidden, shown
    r1, dup, r2, r3, active, every, hidden, shown = run(as_agent(server, "gamma", go))
    assert dup["status"] == "duplicate" and dup["support"] == 2
    assert r1["id"] in [x["id"] for x in r2["conflicts"]]            # write-time conflict check
    assert r3["superseded"] == [r1["id"]]
    assert r1["id"] not in [x["id"] for x in active]
    old = next(x for x in every if x["id"] == r1["id"])
    assert old["valid_to"] and old["superseded_by"] == r3["id"] and old["support"] == 2
    page = server["root"] / "gamma" / r1["page"]
    assert page.exists() and f"superseded_by: {r3['id']}" in page.read_text()   # kept, not deleted
    assert r1["page"] not in [h["page"] for h in hidden["hits"]]
    assert r1["page"] in [h["page"] for h in shown["hits"]]
    with pytest.raises(RuntimeError, match=f"denied: rule {r1['id']} is not one of alpha's rules"):
        run(as_agent(server, "alpha", lambda s: c.call(s, "rule_add", text="x rule", source="s", supersedes=[r1["id"]])))


def test_facts_keep_history_support_and_late_old_values(server):
    async def go(s):
        await c.call(s, "fact_record", key="heron.tidepool", value="81.5%", source="a.md", as_of="2026-10-01")
        sup = await c.call(s, "fact_record", key="heron.tidepool", value="81.5%", source="b.md", as_of="2026-10-05")
        new = await c.call(s, "fact_record", key="heron.tidepool", value="84.0%", source="c.md", as_of="2026-11-01")
        late = await c.call(s, "fact_record", key="heron.tidepool", value="79.0%", source="d.md", as_of="2026-09-01")
        miss = await c.call(s, "fact_current", key="nope")
        return sup, new, late, miss
    sup, new, late, miss = run(as_agent(server, "alpha", go))
    assert sup["status"] == "supported" and sup["current"]["support"] == 2
    assert new["current"]["value"] == "84.0%" and len(new["history"]) == 2
    assert late["status"] == "history" and late["current"]["value"] == "84.0%" and len(late["history"]) == 3
    assert miss["miss"] is True


def test_fact_list_and_facts_in_search_over_the_wire(server):
    async def go(s):
        await c.call(s, "fact_record", key="user.age", value="54", source="chat", as_of="2026-12-13")
        return (await c.call(s, "fact_list", prefix="user."),
                await c.call(s, "memory_search", query="how old am I", cached=False))
    listed, found = run(as_agent(server, "beta", go))
    assert [(f["key"], f["value"]) for f in listed["facts"]] == [("user.age", "54")]
    assert [(f["ns"], f["key"], f["value"]) for f in found["facts"]] == [("beta", "user.age", "54")]


def test_fact_windows_never_overlap_and_dates_are_real(server):
    async def go(s):
        f = lambda v, d: c.call(s, "fact_record", key="wren.size", value=v, source="s.md", as_of=d)
        await f("v1", "2026-01-01"); await f("v2", "2026-03-01"); mid = await f("v3", "2026-02-01")
        again = await f("v3", "2026-02-01")                        # same value, same date: support, no new row
        early = await f("v2", "2026-02-15")                        # current value seen earlier: start moves back
        return mid, again, early
    mid, again, early = run(as_agent(server, "alpha", go))
    assert mid["status"] == "history" and again["status"] == "supported" and len(again["history"]) == 3
    win = sorted((h["as_of"], h["valid_to"] or "9999") for h in early["history"])
    assert win == [("2026-01-01", "2026-02-01"), ("2026-02-01", "2026-02-15"), ("2026-02-15", "9999")]
    assert early["current"]["value"] == "v2" and early["current"]["support"] == 2
    for bad in ("2026-13-45", "２０２６-01-01"):
        with pytest.raises(RuntimeError, match="as_of"):
            run(as_agent(server, "alpha", lambda s, bad=bad: c.call(
                s, "fact_record", key="k", value="v", source="s", as_of=bad)))


def test_private_rules_stay_with_their_owner(server):
    async def go(s):
        pub = await c.call(s, "rule_add", text="Deploys go out on Thursdays only.", source="s1")
        prv = await c.call(s, "rule_add", text="The Corvid vault password is zulu-77.", source="s2", private=True)
        return pub, prv
    pub, prv = run(as_agent(server, "beta", go))
    async def peek(s):
        hits = (await c.call(s, "memory_search", query="Corvid vault password", scope="beta"))["hits"]
        return [h["page"] for h in hits]
    pages = run(as_agent(server, "alpha", peek))
    assert prv["page"] not in pages
    with pytest.raises(RuntimeError, match="is private"):
        run(as_agent(server, "alpha", lambda s: c.call(s, "memory_get", ref=f"beta:{prv['page']}")))
    assert "Thursdays" in run(as_agent(server, "alpha", lambda s: c.call(s, "memory_get", ref=f"beta:{pub['page']}")))["text"]


def test_own_ref_with_a_colon_in_the_page_name(server):
    run(as_agent(server, "gamma", lambda s: c.call(s, "memory_write", page="wiki/at-10:00.md", text="# Ten\n\nStandup.\n")))
    assert "Standup" in run(as_agent(server, "gamma", lambda s: c.call(s, "memory_get", ref="wiki/at-10:00.md")))["text"]


def test_index_mode_rows_resolve_to_the_same_chunks(server):
    async def go(s):
        full = await c.call(s, "memory_search", query="Kestrel cache latency")
        idx = await c.call(s, "memory_search", query="Kestrel cache latency", mode="index")
        got = await c.call(s, "memory_get", ref=idx["rows"][0]["ref"])
        return full, idx, got
    full, idx, got = run(as_agent(server, "beta", go))
    assert [r["page"] for r in idx["rows"]] == [h["page"] for h in full["hits"]]
    assert len(idx["rows"][0]["snippet"]) <= 200 and got["text"] == full["hits"][0]["text"]


def test_rule_rows_rebuild_from_markdown(server):
    from agentknowledgehub.service import MemoryService
    svc = MemoryService(server["root"], "gamma")
    svc.rule_add("First paragraph of a long rule.\n\nSecond paragraph, also part of the rule.", "s9")
    before = svc.rules(include_superseded=True)
    assert svc.rebuild_rules() == len(before)
    after = svc.rules(include_superseded=True)
    sec = lambda t: None if t is None else int(t)                     # pages keep whole seconds, in UTC
    strip = lambda rs: [(r["id"], r["text"], r["superseded_by"], r["support"], sec(r["created"]), sec(r["valid_to"]))
                        for r in rs]
    assert strip(after) == strip(before)


def test_search_cache_hits_rewording_stays_per_agent_and_drops_stale(server):
    root = server["root"]
    (root / "alpha" / "wiki" / "cache-src.md").write_text("# Grebe\n\nThe Grebe model scored 72.4% on Marsh.\n")

    async def save(s):
        r = await c.call(s, "cache_save", question="What score did the Grebe model get on the Marsh benchmark?",
                         answer="72.4%", pages=["wiki/cache-src.md"])
        hit = await c.call(s, "cache_lookup", question="How well did Grebe do on Marsh?")
        far = await c.call(s, "cache_lookup", question="Which dataset did the Wren notes describe?")
        return r, hit, far
    r, hit, far = run(as_agent(server, "alpha", save))
    assert r["status"] == "saved" and r["pages"] == ["wiki/cache-src.md"]
    assert hit["candidates"] and hit["candidates"][0]["answer"] == "72.4%"
    assert all(x["answer"] != "72.4%" for x in far["candidates"])
    other = run(as_agent(server, "beta", lambda s: c.call(s, "cache_lookup", question="How well did Grebe do on Marsh?")))
    assert other["miss"] is True                                     # caches are per agent
    (root / "alpha" / "wiki" / "cache-src.md").write_text("# Grebe\n\nThe Grebe model scored 75.0% on Marsh.\n")
    after = run(as_agent(server, "alpha", lambda s: c.call(s, "cache_lookup", question="How well did Grebe do on Marsh?")))
    assert after["miss"] is True and after["dropped_stale"] == 1    # source changed: entry dropped, never served


def test_search_cache_refuses_bad_sources_and_expires(server):
    adir = server["root"] / "alpha"
    (adir / "raw").mkdir(exist_ok=True); (adir / "raw" / "src.md").write_text("raw source\n")
    (adir / "CLAUDE.md").write_text("instructions\n")
    link = adir / "wiki" / "link.md"
    if not link.exists():
        link.symlink_to(server["root"] / "beta" / "wiki" / "b.md")
    for pages in (["wiki/nope.md"], ["../beta/wiki/b.md"], ["/etc/passwd"], ["beta:wiki/b.md"], [],
                  ["raw/src.md"], ["CLAUDE.md"], ["wiki/private/diary.md"], ["wiki/link.md"]):
        with pytest.raises(RuntimeError):
            run(as_agent(server, "alpha", lambda s, p=pages: c.call(
                s, "cache_save", question="q?", answer="a", pages=p)))
    with pytest.raises(RuntimeError):
        run(as_agent(server, "alpha", lambda s: c.call(s, "cache_save", question="q?", answer=" ", pages=["wiki/a.md"])))
    from agentknowledgehub.service import MemoryService
    svc = MemoryService(server["root"], "gamma")
    svc.cache_save("Which dataset do the Gamma notes cover?", "Wren", ["wiki/g.md"], ttl_days=1e-6)
    import time; time.sleep(0.2)
    res = svc.cache_lookup("Which dataset do the Gamma notes cover?")
    assert res["miss"] is True and res["dropped_expired"] == 1


def test_persona_is_shared_soul_is_own_and_propose_never_edits(server):
    root = server["root"]
    (root / ".persona" / "user").mkdir(parents=True, exist_ok=True)
    (root / ".persona" / "user" / "PERSONA.md").write_text("# Persona\n\n- Uses uv for Python.\n")
    (root / ".persona" / "user" / "SOUL.md").write_text("# Soul\n\n- Answer first.\n")
    for ns, line in (("alpha", "Alpha tracks herons."), ("beta", "Beta tracks egrets.")):
        (root / ".persona" / "agents" / ns).mkdir(parents=True, exist_ok=True)
        (root / ".persona" / "agents" / ns / "SOUL.md").write_text(f"# Soul\n\n- {line}\n")

    async def read(s):
        return await c.call(s, "persona_get"), await c.call(s, "soul_get")
    pa, sa = run(as_agent(server, "alpha", read))
    pb, sb = run(as_agent(server, "beta", read))
    assert pa == pb and "uv for Python" in pa["persona"]["text"] and "Answer first" in pa["soul"]["text"]
    assert "herons" in sa["text"] and "egrets" not in sa["text"]       # each agent gets only its own soul
    assert "egrets" in sb["text"] and "herons" not in sb["text"]
    gamma = run(as_agent(server, "gamma", lambda s: c.call(s, "soul_get")))
    assert gamma["miss"] is False and "gamma" in gamma["text"] and "herons" not in gamma["text"]   # init template
    before = (root / ".persona" / "user" / "PERSONA.md").read_text()
    r = run(as_agent(server, "alpha", lambda s: c.call(s, "persona_propose", target="user",
                                                        claim="Prefers bun over npm for JavaScript.",
                                                        evidence="log 2026-11-30: user asked to switch to bun")))
    assert r["queued"] is True
    assert (root / ".persona" / "user" / "PERSONA.md").read_text() == before   # never edits a served file
    for bad in ({"target": "beta", "claim": "x" * 20, "evidence": "somewhere"},
                {"target": "user", "claim": "short", "evidence": "somewhere"},
                {"target": "user", "claim": "x" * 20, "evidence": ""}):
        with pytest.raises(RuntimeError):
            run(as_agent(server, "alpha", lambda s, b=bad: c.call(s, "persona_propose", **b)))


def test_oversize_persona_is_refused_not_truncated(server):
    root = server["root"]
    p = root / ".persona" / "agents" / "beta" / "SOUL.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    good = p.read_text() if p.exists() else ""
    p.write_text("# Soul\n" + "".join(f"- line {i}\n" for i in range(60)))
    with pytest.raises(RuntimeError):
        run(as_agent(server, "beta", lambda s: c.call(s, "soul_get")))
    p.write_text(good)


def test_search_flags_a_question_only_when_it_comes_back(server):
    import sqlite3
    q = "Which dataset do the Gamma notes talk about?"
    db = server["root"] / ".index" / "memservice.db"

    def age_log():                                                  # pretend every logged ask is an hour old
        con = sqlite3.connect(db)
        with con:
            con.execute("update asked set at = at - 3600")
        con.close()

    async def ask(s):
        return await c.call(s, "memory_search", query=q)
    first = run(as_agent(server, "gamma", ask))
    soon = run(as_agent(server, "gamma", ask))                      # same task, minutes later: not a second ask
    assert first["asked_before"] is False and soon["asked_before"] is False
    age_log()
    other = run(as_agent(server, "gamma", lambda s: c.call(s, "memory_search", query="Who wrote the Gamma notes?")))
    again = run(as_agent(server, "gamma", ask))
    retry = run(as_agent(server, "gamma", lambda s: c.call(s, "memory_search", query=q, cached=False, mode="index")))
    assert other["asked_before"] is False and again["asked_before"] is True and retry["asked_before"] is True
    beta = run(as_agent(server, "beta", ask))
    assert beta["asked_before"] is False                                     # each agent has its own log
    allscope = run(as_agent(server, "gamma", lambda s: c.call(s, "memory_search", query=q, scope="all")))
    assert "asked_before" not in allscope
    from agentknowledgehub.service import MemoryService
    MemoryService(server["root"], "gamma").cache_save(q, "Wren", ["wiki/g.md"])
    hit = run(as_agent(server, "gamma", ask))
    assert hit["cache_only"] is True and hit["asked_before"] is True        # a cache hit still carries the flag


def test_table_tools_over_mcp(server):
    async def go(s):
        added = await c.call(s, "table_add", table="proteins", key="name",
                             rows=[{"name": "KRAS", "phase": 2}, {"name": "TP53", "phase": 3}])
        q = await c.call(s, "table_query", table="proteins", where={"phase": {">=": 3}})
        lst = await c.call(s, "table_list")
        return added, q, lst
    added, q, lst = run(as_agent(server, "alpha", go))
    assert added["rows"] == 2 and [r["name"] for r in q["rows"]] == ["TP53"]
    assert lst["tables"][0]["table"] == "proteins"
    with pytest.raises(RuntimeError):                                       # tables are per agent
        run(as_agent(server, "beta", lambda s: c.call(s, "table_query", table="proteins")))
