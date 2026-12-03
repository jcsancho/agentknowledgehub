"""Fleet memory policy: own scope by default, explicit cross-agent reads, cross-agent writes via review."""
import json

import pytest

pytest.importorskip("fastembed")

from agentknowledgehub.fleet import Denied, FleetMemory  # noqa: E402


@pytest.fixture
def fleet(tmp_path):
    for ns, page, body in [("alpha", "wiki/a.md", "The Heron router reached 81.5% on Tidepool."),
                           ("beta", "wiki/b.md", "The Kestrel cache cut latency by 40 ms."),
                           ("gamma", "wiki/c.md", "Gamma private note about the Osprey budget.")]:
        (tmp_path / ns / "wiki").mkdir(parents=True)
        (tmp_path / ns / page).write_text(f"# {ns} page\n\n{body}\n")
    (tmp_path / ".index").mkdir()
    (tmp_path / ".index" / "acl.json").write_text(json.dumps({"alpha": {"read": ["*"], "propose": ["*"]},
        "beta": {"read": ["*"], "propose": ["*"]}, "gamma": {"read": ["beta"], "propose": []}}))
    FleetMemory._indexes.clear()
    return tmp_path


def test_default_scope_is_own(fleet):
    r = FleetMemory(fleet, "alpha").search("Kestrel cache latency")
    assert r["namespaces"] == ["alpha"] and all(h["ns"] == "alpha" for h in r["hits"])


def test_global_scope_labels_and_skips_unreadable(fleet):
    r = FleetMemory(fleet, "alpha").search("Kestrel cache latency", scope="all")
    assert r["namespaces"] == ["alpha", "beta"]                  # gamma not readable by alpha
    assert any(h["ns"] == "beta" and "Kestrel" in h["text"] for h in r["hits"])
    with pytest.raises(Denied):
        FleetMemory(fleet, "alpha").search("Osprey", scope=["gamma"])
    assert FleetMemory(fleet, "beta").search("Osprey", scope=["gamma"])["hits"]
    assert FleetMemory(fleet, "alpha").search("Kestrel", scope="beta")["namespaces"] == ["beta"]
    with pytest.raises(ValueError):
        FleetMemory(fleet, "alpha").search("x", scope=["../etc"])


def test_own_write_is_markdown_and_searchable(fleet):
    m = FleetMemory(fleet, "alpha")
    m.search("warm up")
    out = m.write("wiki/new.md", "# New\n\nThe Plover index holds 9,876 entries.\n")
    assert out["status"] == "written" and (fleet / "alpha" / "wiki" / "new.md").exists()
    assert m.search("Plover index entries")["hits"][0]["page"] == "wiki/new.md"


def test_replaced_and_deleted_pages_leave_no_stale_hits(fleet):
    m = FleetMemory(fleet, "alpha")                       # index not loaded yet
    m.write("wiki/a.md", "# alpha page\n\nThe Heron router reached 90.0% on Tidepool.\n")
    hits = m.search("Heron router Tidepool")["hits"]
    assert [h["page"] for h in hits].count("wiki/a.md") == 1 and "90.0%" in hits[0]["text"]
    m.write("wiki/q.md", "# Q\n\nTemporary Wren note.\n")
    m.write("wiki/q.md", "")
    assert all(h["page"] != "wiki/q.md" for h in m.search("Temporary Wren note")["hits"])


def test_cross_write_is_a_proposal_until_owner_accepts(fleet):
    a, b = FleetMemory(fleet, "alpha"), FleetMemory(fleet, "beta")
    p = a.write("wiki/tip.md", "# Tip\n\nThe Sandpiper feed updates hourly.\n", ns="beta")
    assert p["status"] == "proposed" and not (fleet / "beta" / "wiki" / "tip.md").exists()
    with pytest.raises(Denied):
        a.review(p["id"], accept=True)
    assert [x["id"] for x in b.pending()] == [p["id"]]
    assert b.review(p["id"], accept=True)["status"] == "written"
    assert (fleet / "beta" / "wiki" / "tip.md").exists()
    with pytest.raises(Denied):
        a.write("wiki/x.md", "# X\n\nno\n", ns="gamma")      # gamma accepts no proposals
    with pytest.raises(ValueError):
        a.write("wiki/x.md", "# X\n\nno\n", ns="nope")


def test_cross_write_on_fresh_root(tmp_path):
    for ns in ("a", "b"):
        (tmp_path / ns / "wiki").mkdir(parents=True)
        (tmp_path / ns / "wiki" / "p.md").write_text(f"# {ns}\n\ntext\n")
    (tmp_path / ".index").mkdir()
    (tmp_path / ".index" / "acl.json").write_text('{"b": {"propose": ["a"]}}')
    FleetMemory._indexes.clear()
    p = FleetMemory(tmp_path, "a").write("wiki/n.md", "# N\n\nnew\n", ns="b")
    pend = FleetMemory(tmp_path, "b").pending()
    assert pend[0]["id"] == p["id"] and "new" in pend[0]["text"] and not pend[0]["replaces_existing"]


def test_rebuild_keeps_accepted_writes(fleet):
    a, b = FleetMemory(fleet, "alpha"), FleetMemory(fleet, "beta")
    b.review(a.write("wiki/tip.md", "# Tip\n\nThe Sandpiper feed updates hourly.\n", ns="beta")["id"], True)
    b.index("beta").build()
    assert any(h["page"] == "wiki/tip.md" for h in b.search("Sandpiper feed")["hits"])


def test_acl_default_is_closed(tmp_path):
    for ns in ("alpha", "beta"):
        (tmp_path / ns / "wiki").mkdir(parents=True)
        (tmp_path / ns / "wiki" / "p.md").write_text(f"# {ns}\n\nThe Wren dataset note of {ns}.\n")
    FleetMemory._indexes.clear()
    m = FleetMemory(tmp_path, "alpha")
    r = m.search("Wren dataset", scope="all")
    assert r["namespaces"] == ["alpha"]
    with pytest.raises(Denied):
        m.write("wiki/x.md", "# x\n", ns="beta")
