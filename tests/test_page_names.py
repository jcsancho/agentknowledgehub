"""index_update and page_patch take a page's short name as well as its full path."""
import pytest

pytest.importorskip("fastembed")

from agentknowledgehub.init import ensure_root  # noqa: E402
from agentknowledgehub.service import MemoryService  # noqa: E402

PAGES = ("wiki/ideas/heron.md", "wiki/reports/2026-12-16.md", "wiki/a/twin.md", "wiki/b/twin.md",
         "wiki/top.md", "wiki/notes/top.md", "wiki/notes/index.md")


@pytest.fixture
def svc(tmp_path):
    ensure_root(tmp_path, "me")
    for rel in PAGES:
        p = tmp_path / "me" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n\nold words\n")
    return MemoryService(tmp_path, "me")


@pytest.mark.parametrize("given, page, link", [
    ("wiki/ideas/heron.md", "wiki/ideas/heron.md", "heron"),
    ("heron", "wiki/ideas/heron.md", "heron"),
    ("heron.md", "wiki/ideas/heron.md", "heron"),
    ("Heron", "wiki/ideas/heron.md", "heron"),
    ("ideas/heron", "wiki/ideas/heron.md", "heron"),
    ("wiki/ideas/heron", "wiki/ideas/heron.md", "heron"),
    ("reports/2026-12-16", "wiki/reports/2026-12-16.md", "reports/2026-12-16|Daily report"),
    ("b/twin", "wiki/b/twin.md", "b/twin"),
    ("top", "wiki/top.md", "top"),                         # like the link [[top]]: an exact path wins
])
def test_short_names_reach_the_page(svc, given, page, link):
    r = svc.index_update(given, f"- [[{link}]] — words")
    assert (r["status"], r["page"]) == ("added", page)
    assert svc.page_patch(given, "old words", "new words")["page"] == page
    assert "new words" in (svc.root / "me" / page).read_text()


def test_ambiguous_name_is_refused_with_the_candidates(svc):
    for call in (lambda: svc.index_update("twin", "- [[a/twin]] — x"), lambda: svc.page_patch("twin", "old", "new")):
        with pytest.raises(ValueError, match=r"wiki/a/twin\.md, wiki/b/twin\.md"):
            call()


@pytest.mark.parametrize("bad", ["nothing", "../heron", "raw/heron.md", "index", "index.md", "wiki/index.md", "log.md",
                                 "", "/", "wiki/", ".md", "wiki/../ideas/heron.md", None])
def test_other_names_are_still_refused(svc, bad):
    before = {p: p.read_bytes() for p in (svc.root / "me").rglob("*.md")}
    with pytest.raises(ValueError, match="not a page.*wiki/<folder>/<slug>.md"):
        svc.page_patch(bad, "old words", "new words")
    with pytest.raises(ValueError, match="not a page.*wiki/<folder>/<slug>.md"):
        svc.index_update(bad, "- [[heron]] — x")
    assert before == {p: p.read_bytes() for p in (svc.root / "me").rglob("*.md")}


def test_full_path_of_an_unwritten_page_still_gets_an_index_line(svc):
    assert svc.index_update("wiki/new/wren.md", "- [[wren]] — soon")["page"] == "wiki/new/wren.md"


def test_name_is_read_literally_not_as_link_syntax(svc):
    d = svc.root / "me" / "wiki" / "notes"
    (d / "c.md").write_text("# C\n\nold words\n")
    with pytest.raises(ValueError, match="not a page"):
        svc.page_patch("c#", "old words", "new words")
    (d / "c#.md").write_text("# C sharp\n\nold words\n")
    assert svc.page_patch("c#", "old words", "new words")["page"] == "wiki/notes/c#.md"
    for bad in ("c|x", "c\\", "c#intro"):
        with pytest.raises(ValueError, match="not a page"):
            svc.page_patch(bad, "old words", "new words")
    assert "old words" in (d / "c.md").read_text()
