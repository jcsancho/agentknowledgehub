"""Tables: per-agent rows an agent adds, filters, sorts and removes; carried in backups."""
import json

import pytest

from agentknowledgehub.init import ensure_root
from agentknowledgehub.service import MemoryService
from agentknowledgehub.share import export_wiki, import_wiki, wiki_delete

PROTEINS = [{"name": "KRAS", "target": "GTPase", "phase": 2, "company": "Acme"},
            {"name": "TP53", "target": "tumour suppressor", "phase": "3"},          # a number given as text
            {"name": "EGFR", "target": "kinase", "phase": 1, "company": "Beta Bio"},
            {"name": "BRAF", "target": "kinase", "phase": None}]


@pytest.fixture
def svc(tmp_path):
    ensure_root(tmp_path / "mem", "radar")
    ensure_root(tmp_path / "mem", "other")
    return MemoryService(tmp_path / "mem", "radar")


def names(r):
    return [x["name"] for x in r["rows"]]


def test_add_query_sort_and_filters(svc):
    r = svc.table_add("proteins", PROTEINS, key="name")
    assert (r["added"], r["replaced"], r["rows"], r["key"]) == (4, 0, 4, "name")
    assert names(svc.table_query("proteins", {"phase": {">=": 2}}, sort="phase")) == ["KRAS", "TP53"]
    assert names(svc.table_query("proteins", {"target": "KINASE"}, sort="name")) == ["BRAF", "EGFR"]
    assert names(svc.table_query("proteins", {"company": {"contains": "bio"}})) == ["EGFR"]
    assert names(svc.table_query("proteins", {"name": {"in": ["kras", "egfr"]}})) == ["KRAS", "EGFR"]
    assert names(svc.table_query("proteins", {"phase": 3})) == ["TP53"]                  # "3" equals 3
    assert names(svc.table_query("proteins", sort="phase", desc=True)) == ["TP53", "KRAS", "EGFR", "BRAF"]
    assert names(svc.table_query("proteins", {"phase": {"<": "x"}})) == []                # number vs word: no match
    page = svc.table_query("proteins", sort="name", limit=3)
    assert page["total"] == 4 and page["returned"] == 3 and "offset=3" in page["more"]
    assert names(svc.table_query("proteins", sort="name", limit=3, offset=3)) == ["TP53"]


def test_key_replaces_and_is_fixed(svc):
    svc.table_add("proteins", PROTEINS, key="name")
    r = svc.table_add("proteins", [{"name": "kras", "target": "GTPase", "phase": 3}])
    assert (r["added"], r["replaced"], r["rows"]) == (0, 1, 4)
    assert svc.table_query("proteins", {"name": "KRAS"})["rows"][0]["phase"] == 3
    with pytest.raises(ValueError, match="key"):
        svc.table_add("proteins", [{"name": "X"}], key="target")
    with pytest.raises(ValueError, match="nothing was added"):
        svc.table_add("proteins", [{"name": "NEW"}, {"target": "no name"}])
    assert svc.table_query("proteins")["total"] == 4
    svc.table_add("notes", [{"a": 1}, {"a": 1}])                                           # no key: plain rows
    assert svc.table_query("notes")["total"] == 2
    with pytest.raises(ValueError, match="without a key"):
        svc.table_add("notes", [{"a": 2}], key="a")


def test_bad_input_is_refused(svc):
    for bad in ([], [{}], [{"a": [1]}], [{"a": {"b": 1}}], [{"bad\nname": 1}], [{"x": "y" * 20000}]):
        with pytest.raises(ValueError):
            svc.table_add("t", bad)
    with pytest.raises(ValueError):
        svc.table_add("Bad Name", [{"a": 1}])
    svc.table_add("t", [{"a": 1}])
    with pytest.raises(ValueError, match="operator"):
        svc.table_query("t", {"a": {"~": 1}})
    with pytest.raises(ValueError, match="no table"):
        svc.table_query("nope")


def test_list_remove_and_per_agent(svc, tmp_path):
    svc.table_add("proteins", PROTEINS, key="name")
    lst = svc.table_list()["tables"]
    assert lst[0]["table"] == "proteins" and lst[0]["rows"] == 4 and lst[0]["columns"][:2] == ["name", "phase"]
    with pytest.raises(ValueError, match="all_rows"):
        svc.table_remove("proteins")
    rid = svc.table_query("proteins", {"name": "BRAF"})["rows"][0]["_id"]
    assert svc.table_remove("proteins", {"_id": rid})["rows"] == 3
    assert svc.table_remove("proteins", {"target": "kinase"})["removed"] == 1
    other = MemoryService(tmp_path / "mem", "other")
    assert other.table_list()["tables"] == []
    with pytest.raises(ValueError, match="no table"):
        other.table_query("proteins")                                                      # tables are per agent
    assert svc.table_remove("proteins", all_rows=True)["dropped"] is True
    assert svc.table_list()["tables"] == []


def test_backup_restore_and_delete(svc, tmp_path):
    svc.table_add("proteins", PROTEINS, key="name")
    out = tmp_path / "out"
    r = export_wiki(tmp_path / "mem", "radar", out, full=True)
    assert r["table_rows"] == 4
    svc.table_remove("proteins", {"name": "BRAF"})
    export_wiki(tmp_path / "mem", "radar", out, full=True)                                        # a removed row leaves the backup
    assert '"BRAF"' not in (out / "tables.jsonl").read_text()
    res = import_wiki(tmp_path / "new", "radar", str(out))
    assert res["table_rows"] == 3
    back = MemoryService(tmp_path / "new", "radar")
    assert names(back.table_query("proteins", sort="name")) == ["EGFR", "KRAS", "TP53"]
    assert back.table_add("proteins", [{"name": "EGFR", "phase": 4}])["replaced"] == 1    # the key survives restore
    share = export_wiki(tmp_path / "mem", "radar", tmp_path / "share")
    assert not (tmp_path / "share" / "tables.jsonl").exists() and "table_rows" not in share
    (out / "tables.jsonl").write_text(json.dumps({"table": "proteins", "row": {"name": "X"}}) + "\n")
    with pytest.raises(SystemExit, match="tables.jsonl"):
        import_wiki(tmp_path / "new2", "radar", str(out))
    wiki_delete(tmp_path / "new", "radar", yes=True)
    ensure_root(tmp_path / "new", "other")
    con = MemoryService(tmp_path / "new", "other")._db()
    assert con.execute("select count(*) from record where ns = 'radar'").fetchone()[0] == 0
    con.close()


def test_review_edge_cases(svc, tmp_path):
    svc.table_add("genes", [{"name": "NAN", "n": 1}, {"name": "INF", "n": 2}], key="name")
    assert names(svc.table_query("genes", {"name": "nan"})) == ["NAN"]                   # words, not numbers
    with pytest.raises(ValueError, match="empty"):
        svc.table_remove("genes", {"n": {}})
    assert svc.table_query("genes")["total"] == 2
    row = svc.table_query("genes", {"name": "NAN"})["rows"][0]
    svc.table_add("genes", [{**row, "n": 5}])                                              # re-add a queried row
    fresh = svc.table_query("genes", {"name": "NAN"})["rows"][0]
    assert fresh["n"] == 5 and svc.table_remove("genes", {"_id": fresh["_id"]})["removed"] == 1
    for bad in ([{"v": 10 ** 400}], [{"v": float("inf")}], [{"_id": 3}]):
        with pytest.raises(ValueError):
            svc.table_add("genes", bad)
    svc.table_add("ids", [{"id": 2, "x": "a"}], key="id")
    r = svc.table_add("ids", [{"id": 2.0, "x": "b"}, {"id": "2", "x": "c"}])
    assert (r["replaced"], r["rows"]) == (2, 1)
    svc.table_add("notes", [{"name": "x", "note": "line one\u2028line two"}], key="name")
    out = tmp_path / "out"
    export_wiki(tmp_path / "mem", "radar", out, full=True)
    back = import_wiki(tmp_path / "new", "radar", str(out))
    assert back["table_rows"] == 3
    nb = MemoryService(tmp_path / "new", "radar")
    assert nb.table_query("notes")["rows"][0]["note"] == "line one\u2028line two"
    assert nb.table_add("ids", [{"id": "2", "x": "d"}])["replaced"] == 1                   # same key form after restore


def test_long_ids_and_numberlike_text_stay_distinct(svc):
    svc.table_add("tweets", [{"id": "1844000000000000001", "t": "first"}, {"id": "1844000000000000002", "t": "second"},
                             {"id": 9007199254740992, "t": "a"}, {"id": 9007199254740993, "t": "b"}], key="id")
    assert svc.table_query("tweets")["total"] == 4
    for x, y in (("1_1", "11"), ("1,2", "12"), ("1E3", "1000")):
        svc.table_add("codes", [{"c": x}, {"c": y}], key="c") if x == "1_1" else svc.table_add("codes", [{"c": x}, {"c": y}])
    assert svc.table_query("codes")["total"] == 6
    svc.table_add("plain", [{"id": 9007199254740992}])
    assert svc.table_remove("plain", {"id": 9007199254740993})["removed"] == 0
    svc.table_add("dec", [{"v": 0.1}, {"v": 2}])
    assert names_v(svc.table_query("dec", {"v": "0.1"})) == [0.1] and names_v(svc.table_query("dec", {"v": {">": 1.5}})) == [2]


def names_v(r):
    return [x["v"] for x in r["rows"]]


def test_round3_keys_bools_and_long_digits(svc):
    svc.table_add("h", [{"id": 1, "v": "num"}, {"id": "#1", "v": "text"}, {"id": "007"}, {"id": 7},
                        {"id": "1.10"}, {"id": "1.1"}], key="id")
    assert svc.table_query("h")["total"] == 6
    svc.table_add("f", [{"f": 1}, {"f": True}, {"f": 0}, {"f": False}])
    assert svc.table_remove("f", {"f": True})["removed"] == 1
    long = "1" * 5000
    svc.table_add("l", [{"id": long}], key="id")                                    # a word, not a number
    assert svc.table_query("l", {"id": long}, sort="id")["total"] == 1
    with pytest.raises(ValueError):
        svc.table_add("l", [{"id": "x", "bad": [1]}])
    assert svc.table_add("l", [{"id": "y"}])["rows"] == 2                              # the database is not left locked
