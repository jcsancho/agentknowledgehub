"""Memory service: search, pages, rules, facts, answer cache and profile on top of FleetMemory.

FleetMemory (fleet.py) is the retrieval and write core. This layer adds:

  - one lock for the whole process, so concurrent MCP calls never interleave index updates
  - private pages: `private: true` in front matter, or anything under wiki/private/, is readable
    only by its owner (search in other scopes drops it, memory_get refuses it)
  - index-first search (mode="index"): short rows with a ref; get(ref) fetches the full chunk
  - rules with validity windows: rule_add writes wiki/rules/rule-<id>.md (Markdown stays the source
    of truth) plus a derived row; a write-time check returns active rules that look like conflicts;
    `supersedes` closes the old rule (valid_to + superseded_by) and rewrites only its front matter.
    Superseded rules are hidden from search unless asked for. Nothing is deleted.
  - facts with history and support: fact_record keeps every value with its dates, evidence quotes
    and a support count; fact_current returns the newest value and the history, fact_list the current values.
    search also returns current facts close to the question (`facts`): own facts in an own-scope search, facts of
    every agent the caller may read in a wider one, private sources included (user's call, Dec 13; matched by
    embedding or by the key's last part; no LLM). An own-scope search checks facts before pages: with a very close
    fact it returns short index rows instead of passages (fact_first); cached=false always returns passages.
  - answer cache: after a real search an agent saves (question, answer, source pages); cache_lookup
    finds earlier questions close in meaning and returns their answers with sources. An entry is
    dropped when any source page changed (sha256) or vanished, or when it is older than its TTL.
    Entries are per agent; the caller confirms the cached question really is its question.
    Only questions that come back are worth saving: an own-scope search logs the question's embedding (never
    its text) and returns asked_before=true when the same agent asked something this close within ASKED_DAYS,
    at least ASKED_GAP_MIN minutes earlier (searching again inside one task is not a question coming back).
  - tables: rows of a catalogue (e.g. proteins: name, target, phase) an agent adds, filters and sorts; per agent,
    carried in a full export. search names the caller's own tables that share a word with the question (name,
    column or cell) with a few matching rows, as a pointer to table_query; never by meaning. An optional key column, fixed when the table is made,
    turns a repeat row into an update.
  - profile: persona_get serves <root>/.persona/user/PERSONA.md and SOUL.md (the same for every agent),
    soul_get the caller's own <root>/.persona/agents/<agent>/SOUL.md. The user edits these files by hand;
    files over the line or byte cap are refused, not truncated.

Identity is the `agent` given when a handle opens (stdio: the --agent flag; HTTP: the access token).
No method here accepts a caller identity as an argument.
"""
from __future__ import annotations

import calendar
import datetime
import hashlib
import json
import math
from fractions import Fraction
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path

import numpy as np

from .fleet import LOCK, Denied, FleetMemory, embed
from .vault import NOT_PAGES, _inside, is_page_rel, list_pages, page_file, pages_dir, raw_dir, safe_page_file, special_file, vault_dir

CONFLICT_SIM = 0.80        # default; mcp_bench.py conflicts reports precision/recall per threshold
DUPLICATE_SIM = 0.97       # a rule this close to an active one is the same rule: support += 1
SNIPPET = 200
GET_CAP = 20000
CACHE_TTL_DAYS = 1
CACHE_MIN_SIM = 0.70     # candidates below this are not returned; the caller still confirms each
CACHE_MAX_PAGES = 12
SECTION_CAP = 3000       # characters of the heading section returned around a full-mode hit
SECTIONS_TOTAL = 16000   # all sections of one search together
SEARCH_CACHE_K = 2       # cached answers returned with an own-scope search
CACHE_ALONE_SIM = 0.92   # a fresh cached answer this close is returned alone, without passages (Dec 2 fix):
                         # on the Nov 26 reworded set no wrong entry reached 0.87 (max 0.870) and no twin 0.92
ASKED_SIM = 0.85         # a question this close to an earlier one counts as asked again. Dec 10 check on 8
                         # reworded pairs (0.76-0.96, 5 of 8 caught) and 10 close-but-different pairs (max 0.835)
ASKED_DAYS = 30          # how long the question log remembers; it holds no answers, so nothing in it goes stale
ASKED_MAX = 2000         # rows kept per agent, newest first
ASKED_GAP_MIN = 30       # an earlier ask counts only if it is at least this old: repeats inside one task don't
FACT_SIM = 0.70          # a current fact this close to the question comes with a search. Dec 13 check on 8
                         # facts x 15 questions: right fact 0.67-0.89, unrelated at most 0.69 ("install" ~ setup folder)
FACT_NAMED_SIM = 0.55    # ...or this close when every word of the key's last part is in the question ("city" in
                         # user.city: 0.67); "name of the tomato disease" to user.name is 0.48
FACT_ALONE_SIM = 0.76    # own-scope full search: a fact this close comes first, with index rows instead of
                         # passages ("how old am I" 0.77). Not reliable alone (wrong facts reach 0.79: "blood type of
                         # Ana" to user.blood-type), so the rows always come too; cached=false gives passages
FACT_K = 5               # facts returned with one search
FACT_SCAN = 20000        # current facts compared per search; `facts_cut` says when there were more
FACT_VECS: dict = {}     # embedding of each fact text, kept for the process so a search embeds only new facts
FACT_VECS_MAX = 50000
TABLE_K = 3              # tables, and matching rows per table, returned with an own-scope search
TABLE_SCAN = 20000       # rows looked at per search
STOP = frozenset("the and are was were what which who whom how why when where does did has have had for from "
                 "with this that these those many much any some all into about there their your you mine".split())
TABLE_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
COLUMN_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_ .-]{0,63}")
TABLE_MAX_ROWS = 500      # rows per table_add call
TABLE_MAX_COLS = 50
TABLE_ROW_CHARS = 10000   # one row as JSON
TABLE_OUT_CHARS = 20000   # rows returned by one table_query
NUMBER_RE = re.compile(r"[+-]?(0|[1-9]\d{0,29})(\.\d{0,29}[1-9])?")   # plain decimals only: "007", "1.10" stay words
TABLE_OPS = ("=", "!=", "<", "<=", ">", ">=", "contains", "in")
HEADING = re.compile(r"^(#{1,6})\s", re.M)
FENCE = re.compile(r"^ {0,3}(```|~~~)", re.M)
PERSONA_MAX_LINES = 40         # per served file; the builder enforces the same cap
PERSONA_MAX_BYTES = 6000
SOURCE_MAX_BYTES = 50_000_000
LINK = re.compile(r"\[\[([^\]\n]+?)\]\]")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
LIST_LINE = re.compile(r"\s*(?:>\s?)*\s*(?:[-*+]\s|\d+\.\s|\|)")     # also inside a > callout
QUOTE = re.compile(r"\s*(?:>\s?)+")
HOME = Path.home()
FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.S)


def front_matter(text: str) -> dict:
    m = FRONT.match((text or "").lstrip("\ufeff \t\r\n"))     # a BOM or blank lines must not hide the flag
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip().lower()] = v.strip()
    return out


PRIVATE_KEY = re.compile(r"^\s*private\s*:(.*)$", re.I)
FALSE_VALUES = {"false", "no", "0", "off"}


def is_private(rel: str, text: str | None) -> bool:
    """Fail closed. Private when the path is under wiki/private/ (any letter case: macOS disks ignore case), or
    when any `private:` line appears near the top of the page (before the first heading, at most 40 lines)
    with a value that is not clearly false. Blank, multi-line, list, quoted or commented values count as private."""
    parts = [x.lower() for x in rel.replace("\\", "/").split("/") if x not in ("", ".")]
    if len(parts) > 2 and parts[0] == "wiki" and parts[1] == "private":
        return True
    for line in (text or "").lstrip("\ufeff").splitlines()[:40]:
        if line.startswith("# "):
            break
        m = PRIVATE_KEY.match(line)
        if m and m.group(1).split("#")[0].strip(" '\"[]").lower() not in FALSE_VALUES:
            return True
    return False


class MemoryService:
    def __init__(self, root: Path | str, agent: str):
        self.root, self.agent = Path(root), agent
        self.mem = FleetMemory(self.root, agent)      # raises on an unknown namespace

    # ---------- storage for rules and facts (derived rows; rules mirror Markdown) ----------
    def _db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.root / ".index" / "memservice.db", timeout=30)
        con.execute("create table if not exists rule(id integer primary key, ns text, page text, text text, "
                    "source text, created real, valid_to real, superseded_by integer, support integer default 1, "
                    "evidence text default '[]', vec blob)")
        try:                                          # rule privacy (added after the first schema)
            con.execute("alter table rule add column private integer default 0")
        except sqlite3.OperationalError:
            pass
        con.execute("create table if not exists fact(id integer primary key, ns text, key text, value text, "
                    "as_of text, valid_to text, support integer default 1, evidence text default '[]', created real)")
        con.execute("create table if not exists persona_proposal(id integer primary key, ns text, target text, "
                    "claim text, evidence text, created real)")
        con.execute("create table if not exists search_cache(id integer primary key, ns text, question text, "
                    "answer text, sources text, created real, expires real, hits integer default 0, vec blob)")
        con.execute("create table if not exists asked(id integer primary key, ns text, at real, vec blob)")
        con.execute("create table if not exists rtable(ns text, tbl text, key text, created real, primary key(ns, tbl))")
        con.execute("create table if not exists record(id integer primary key, ns text, tbl text, k text, data text, "
                    "updated real)")
        return con

    def _private(self, ns: str, rel: str, text: str | None) -> bool:
        """is_private on the page as named and on the real file behind it (a symlink to a private page is
        private; a link that leaves the agent's wiki is refused as private)."""
        if is_private(rel, text):
            return True
        wiki = pages_dir(self.root, ns).resolve()
        real = page_file(self.root, ns, rel).resolve()
        if not real.is_relative_to(wiki) and real.exists():
            return True
        return real.exists() and is_private("wiki/" + real.relative_to(wiki).as_posix(), text)

    def _page_text(self, ns: str, rel: str) -> str | None:
        if not is_page_rel(self.root, ns, rel):
            return None
        try:
            p = safe_page_file(self.root, ns, rel)
        except PermissionError:
            return None
        return p.read_text(errors="replace") if p.is_file() else None

    def _hidden_pages(self, ns: str) -> set[str]:
        """Superseded rule pages of a namespace (hidden from search by default)."""
        con = self._db()
        rows = con.execute("select page from rule where ns = ? and valid_to is not null", (ns,)).fetchall()
        con.close()
        return {r[0] for r in rows}

    # ---------- read ----------
    @staticmethod
    def _section(page_text: str, chunk: str) -> str:
        """The heading section of page_text that holds chunk (capped around the chunk), or "" if not found."""
        paras = [p.strip() for p in re.split(r"\n\s*\n", chunk) if p.strip()]
        if not paras:
            return ""
        pos = page_text.find(chunk)
        if pos < 0 or page_text.find(chunk, pos + 1) >= 0:      # not verbatim, or repeated: anchor on the ends
            first, last = paras[0][:120], paras[-1][-120:]
            starts = [m.start() for m in re.finditer(re.escape(first), page_text)]
            ends = {st: page_text.find(last, st) for st in starts}
            fits = [st for st in starts if ends[st] >= 0 and ends[st] - st <= 2 * len(chunk) + 200]
            if not fits:
                return ""
            # the occurrence whose last paragraph follows closest; a tie means the chunk itself repeats: ambiguous
            best = min(fits, key=lambda st: ends[st] - st)
            if sum(1 for st in fits if ends[st] - st == ends[best] - best) > 1:
                return ""
            pos = best
        end_chunk = pos + len(chunk)
        mid = pos + len(chunk) // 2                       # the heading over most of the chunk, not its first line
        fences = [m.start() for m in FENCE.finditer(page_text)]
        inside = lambda at: sum(1 for f in fences if f < at) % 2 == 1      # a "# comment" in a code block
        heads = [(m.start(), len(m.group(1))) for m in HEADING.finditer(page_text) if not inside(m.start())]
        before = [h for h in heads if h[0] <= mid]
        start, level = before[-1] if before else (0, 0)
        stop = next((h[0] for h in heads if h[0] > max(start, pos) and h[0] >= mid and (level == 0 or h[1] <= level)),
                    len(page_text))
        start, stop = min(start, pos), max(stop, min(end_chunk, len(page_text)))   # always covers the chunk
        if stop - start > SECTION_CAP:                    # long section: a window around the chunk
            room = max(0, SECTION_CAP - len(chunk))
            start = max(start, pos - room // 2)
            stop = min(stop, start + SECTION_CAP)
        return page_text[start:stop].strip()

    def _add_sections(self, hits: list[dict]):
        """Give each full-mode hit the heading section around it; a later hit whose passage lies inside a section
        already shown gets `same_section_as` instead, and sections stop once SECTIONS_TOTAL characters are used."""
        shown, used = [], 0
        for i, h in enumerate(hits):
            core = re.sub(r"\A(?:#{1,6}\s[^\n]*\n+)+", "", h["text"]).strip() or h["text"]   # minus heading lines
            j = next((j for j, sec in shown if hits[j]["ns"] == h["ns"] and hits[j]["page"] == h["page"]
                      and core in sec), None)
            if j is not None:
                h["same_section_as"] = j
                continue
            sec = self._section(self._page_text(h["ns"], h["page"]) or "", h["text"])
            if not sec or len(sec) <= len(h["text"]) + 40 or used + len(sec) > SECTIONS_TOTAL:
                continue
            shown.append((i, sec))
            used += len(sec)
            h["section"] = sec

    def search(self, query: str, scope="own", mode: str = "full", k: int = 8,
               include_superseded: bool = False, sections: bool = True, cached: bool = True) -> dict:
        """Hybrid search. Full mode adds each hit's heading section (sections=True). An own-scope search also
        returns earlier cached answers to questions close in meaning (cached=True) and, when a cached answer's
        source pages changed, the old answer with the changed pages to check (never as an answer)."""
        if mode not in ("full", "index"):
            raise ValueError("mode is 'full' or 'index'")
        extra, more = {}, None
        if scope == "own" and (query or "").strip():
            try:                                      # tells the agent whether this answer is worth a cache_save
                extra["asked_before"] = self._seen_before(query)
            except Exception as e:
                extra = {"asked_before": False, "cache_error": f"{type(e).__name__}: {e}"[:200]}
        if cached and scope == "own" and (query or "").strip():
            try:                                      # the cache is a bonus: search works without it
                c = self.cache_lookup(query, k=SEARCH_CACHE_K)
                extra.update({"cached": c["candidates"], **({"outdated": c["outdated"]} if c["outdated"] else {})})
            except Exception as e:
                extra.update({"cached": [], "cache_error": f"{type(e).__name__}: {e}"[:200]})
            top = (extra.get("cached") or [None])[0]
            if top and top["similarity"] >= CACHE_ALONE_SIM and not extra.get("outdated"):
                # a strong, fresh hit: send it alone so a repeat costs one small result, not 16,000 characters
                return {"mode": mode, "cache_only": True, "cached": [top], ("hits" if mode == "full" else "rows"): [],
                        **self._extras(query, [self.agent]), "miss": False, "asked_before": extra["asked_before"],
                        "note": "a cached answer to a question very close to yours; use it only if its "
                                "cached_question asks the same thing, else search again with cached=false"}
        fact_first = False
        if cached and scope == "own" and (query or "").strip():
            more = self._extras(query, [self.agent])
            if mode == "full" and more["facts"] and more["facts"][0]["similarity"] >= FACT_ALONE_SIM:
                # a saved fact likely answers it: send short page rows, not sections, so the reply stays small
                # but a page about someone else ("blood type of Ana" vs user.blood-type) still shows up
                mode, fact_first = "index", True
        with LOCK:
            # ask for more than needed, then drop private pages of other agents and superseded rules
            # (fetch again with a bigger pool if filtering left a namespace short)
            for mult in (3, 12):
                r = self.mem.search(query, scope=scope, k=k * mult, per_ns=3 * mult)
                hidden = {ns: (set() if include_superseded else self._hidden_pages(ns)) for ns in r["namespaces"]}
                per_ns_cap = k if len(r["namespaces"]) == 1 else 3
                fetched = k * mult if len(r["namespaces"]) == 1 else 3 * mult
                kept, count, raw = [], {}, {}
                for h in r["hits"]:
                    ns = h["ns"]
                    raw[ns] = raw.get(ns, 0) + 1
                    if h["page"] in hidden[ns]:
                        continue
                    if ns != self.agent and self._private(ns, h["page"], self._page_text(ns, h["page"])):
                        continue
                    if count.get(ns, 0) >= per_ns_cap:
                        continue
                    count[ns] = count.get(ns, 0) + 1
                    kept.append(h)
                short = [ns for ns in r["namespaces"] if count.get(ns, 0) < per_ns_cap and raw.get(ns, 0) >= fetched]
                if not short:
                    break
            if mode == "index":
                rows = []
                for h in kept:
                    cid = self._chunk_id(h)
                    rows.append({"ref": f"{h['ns']}:{h['page']}#{cid}", "ns": h["ns"], "page": h["page"],
                                 "title": h["title"], "snippet": " ".join(h["text"].split())[:SNIPPET],
                                 "score": h["score"]})
                out = {"mode": "index", "rows": rows, "namespaces": r["namespaces"], "ms": r["ms"],
                       "miss": not rows, **extra, **self._building(r)}
            else:
                if sections:
                    self._add_sections(kept)
                out = {"mode": "full", "hits": kept, "namespaces": r["namespaces"], "ms": r["ms"], "miss": not kept,
                       **extra, **self._building(r)}
        if more is None:                                  # outside the lock: may embed new facts
            more = self._extras(query, r["namespaces"])
        out.update(more)
        out["miss"] = out["miss"] and not more["facts"] and not any(not t.get("weak") for t in more["tables"])
        if fact_first:
            out.update({"fact_first": True, "note": "a saved fact very close to your question, with short page rows "
                        "instead of passages; if the fact is not what you asked (a row may be), memory_get the row's ref "
                        "or search again with cached=false"})
        return out

    def _extras(self, query: str, namespaces: list[str]) -> dict:
        """Facts and own tables matching the question. A bonus like the cache: an error here never fails a search."""
        out = {"facts": [], "tables": []}
        try:
            out["facts"], cut = self._fact_hits(query, namespaces)
            if cut:
                out["facts_cut"] = True
        except Exception as e:
            out["fact_error"] = f"{type(e).__name__}: {e}"[:200]
        try:
            out["tables"], cut = self._table_hits(query)
            if cut:
                out["tables_cut"] = True
        except Exception as e:
            out["table_error"] = f"{type(e).__name__}: {e}"[:200]
        return out

    @staticmethod
    def _words(text: str) -> set[str]:
        """Content words, plural 's' dropped: 'Which proteins target KRAS?' -> {protein, target, kras}."""
        ws = {w for w in re.findall(r"\w+", (text or "").lower()) if len(w) >= 3 and w not in STOP}
        return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in ws}

    def _table_hits(self, query: str) -> tuple[list[dict], bool]:
        """Own tables whose name, a column or a cell shares a content word with the question, with up to TABLE_K
        rows whose cells hold such a word, and whether TABLE_SCAN cut the rows looked at. A pointer: table_query
        gives the full answer. Each table says if only a column matched (`weak`: a generic word like "name")."""
        words = self._words(query)
        if not words:
            return [], False
        con = self._db()
        try:
            tabs = [t for (t,) in con.execute("select tbl from rtable where ns = ? order by tbl", (self.agent,))]
            counts = dict(con.execute("select tbl, count(*) from record where ns = ? group by tbl", (self.agent,)))
            data = con.execute("select tbl, data from record where ns = ? order by tbl, id limit ?",
                               (self.agent, TABLE_SCAN)).fetchall()
        finally:
            con.close()
        found = {}
        for t in tabs:
            found[t] = {"table": t, "rows": counts.get(t, 0), "columns": {}, "matching_rows": [], "score": 0,
                        "name": bool(self._words(t.replace("_", " ").replace("-", " ")) & words)}
        for t, d in data:
            f = found.get(t)
            if f is None:
                continue
            row = json.loads(d)
            for c in row:
                f["columns"][c] = f["columns"].get(c, 0) + 1
            cells = set().union(*(self._words(str(v)) for v in row.values() if v is not None)) if row else set()
            hit = len(cells & words)
            if hit:
                f["score"] += hit
                if len(f["matching_rows"]) < TABLE_K:
                    f["matching_rows"].append(row)
        out = []
        for f in found.values():
            cols = [c for c in f["columns"] if self._words(c.replace("_", " ")) & words]
            if not (f["name"] or cols or f["matching_rows"]):
                continue
            out.append({"table": f["table"], "rows": f["rows"], "matched_columns": cols,
                        **({"weak": True} if not (f["name"] or f["matching_rows"]) else {}),
                        "columns": sorted(f["columns"], key=lambda c: (-f["columns"][c], c))[:TABLE_MAX_COLS],
                        "matching_rows": f["matching_rows"],
                        "rank": (f["name"] + bool(cols), f["score"])})
        out.sort(key=lambda x: x["rank"], reverse=True)
        for x in out:
            del x["rank"]
        return out[:TABLE_K], sum(counts.values()) > TABLE_SCAN

    def _fact_hits(self, query: str, namespaces: list[str]) -> tuple[list[dict], bool]:
        """Current facts of these namespaces close to the question, best first, and whether FACT_SCAN cut them:
        close in meaning ("user age: 54" for "how old am I"), or a little less close when every word of the key's
        last part is in the question ("city" for user.city, "blood type" for user.blood-type). Fact embeddings
        are kept in FACT_VECS, so a search embeds only facts it has not seen."""
        words = set(re.findall(r"\w+", (query or "").lower()))
        if not words or not namespaces:
            return [], False
        con = self._db()
        try:
            rows = con.execute(f"select ns, key, value, as_of, support from fact where valid_to is null "
                               f"and ns in ({','.join('?' * len(namespaces))}) order by as_of desc, id desc limit ?",
                               (*namespaces, FACT_SCAN + 1)).fetchall()
        finally:
            con.close()
        cut = len(rows) > FACT_SCAN
        rows = rows[:FACT_SCAN]
        if not rows:                                  # no facts: the embedding model is not loaded
            return [], False
        name = lambda key: " ".join(re.split(r"[._/\s-]+", key)).strip()
        texts = [f"{name(k)}: {v[:200]}" for _, k, v, *_ in rows]
        if len(FACT_VECS) + len(texts) > FACT_VECS_MAX:
            FACT_VECS.clear()
        new = [t for t in dict.fromkeys(texts) if t not in FACT_VECS]
        if new:
            FACT_VECS.update(zip(new, embed(new)))
        sims = np.stack([FACT_VECS[t] for t in texts]) @ embed([query.strip()])[0]
        found = []
        for sim, (ns, k, v, a, sup) in zip(sims, rows):
            part = [w for w in re.split(r"[_/\s-]+", k.lower().rsplit(".", 1)[-1]) if w]
            named = bool(part) and all(w in words for w in part) and len("".join(part)) >= 3
            if sim < FACT_SIM and not (named and sim >= FACT_NAMED_SIM):
                continue
            found.append({"ns": ns, "key": k, "value": v, "as_of": a, "support": sup, "similarity": round(float(sim), 3)})
        return sorted(found, key=lambda f: -f["similarity"])[:FACT_K], cut

    @staticmethod
    def _building(r: dict) -> dict:
        return {key: r[key] for key in ("vectors_building", "vector_errors") if r.get(key)}

    def _chunk_id(self, h: dict) -> int:
        idx = self.mem.index(h["ns"]).load()
        for i, c in enumerate(idx.chunks):
            if c["alive"] and c["page"] == h["page"] and c["text"] == h["text"]:
                return i
        return -1

    def get(self, ref: str) -> dict:
        """ref: 'wiki/x.md' (own), 'ns:wiki/x.md', or 'ns:wiki/x.md#<chunk>' from an index-mode row."""
        head = ref.split(":", 1)[0]
        ns, rest = (ref.split(":", 1) if ":" in ref and "/" not in head else (self.agent, ref))
        page, _, cid = rest.partition("#")
        if ns not in self.mem.namespaces():
            raise ValueError(f"unknown namespace: {ns}")
        if not is_page_rel(self.root, ns, page):
            raise ValueError("pages are wiki/**.md (not index.md, log.md, CLAUDE.md or dot-folders)")
        if ns != self.agent and not self.mem._allowed(ns, "read"):
            raise Denied(f"{self.agent} may not read {ns}")
        with LOCK:
            text = self._page_text(ns, page)
            if ns != self.agent:
                if self._private(ns, page, text):
                    raise Denied(f"{ns}:{page} is private")
            if text is None:
                raise KeyError(f"no page {ns}:{page}")
            if cid:
                idx = self.mem.index(ns).load()
                i = int(cid)
                if not (0 <= i < len(idx.chunks)) or idx.chunks[i]["page"] != page or not idx.chunks[i]["alive"]:
                    raise KeyError(f"stale ref {ref}")
                return {"ref": ref, "ns": ns, "page": page, "text": idx.chunks[i]["text"]}
            return {"ref": ref, "ns": ns, "page": page, "text": text[:GET_CAP], "truncated": len(text) > GET_CAP}

    # ---------- write ----------
    def write(self, page: str, text: str) -> dict:
        with LOCK:
            return self.mem.write(page, text)

    def propose(self, target: str, page: str, text: str) -> dict:
        if target == self.agent:
            raise ValueError("use memory_write for your own wiki")
        with LOCK:
            return self.mem.write(page, text, ns=target)

    def pending(self) -> list[dict]:
        with LOCK:
            return self.mem.pending()

    def review(self, pid: int, accept: bool) -> dict:
        with LOCK:
            return self.mem.review(pid, accept)

    # ---------- rules ----------
    def _rule_md(self, rid: int, text: str, source: str, created: float, valid_to: float | None,
                 superseded_by: int | None, support: int, evidence: list, private: bool = False) -> str:
        fm = [f"rule_id: {rid}", f"source: {source}", f"created: {time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(created))}",
              f"valid_to: {'' if valid_to is None else time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(valid_to))}",
              f"superseded_by: {'' if superseded_by is None else superseded_by}", f"support: {support}"]
        if private:
            fm.append("private: true")
        ev = "".join(f"- {e}\n" for e in evidence)
        return "---\n" + "\n".join(fm) + "\n---\n" + f"# Rule {rid}\n\n{text}\n\n## Sources\n\n{ev or '- ' + source + chr(10)}"

    def _write_rule_page(self, con, rid: int):
        ns, page, text, source, created, valid_to, sup, support, evidence, private = con.execute(
            "select ns, page, text, source, created, valid_to, superseded_by, support, evidence, private from rule "
            "where id = ?", (rid,)).fetchone()
        if not private and page and is_private(page, self._page_text(ns, page)):   # flag added by hand in the page
            private = 1
            con.execute("update rule set private = 1 where id = ?", (rid,)); con.commit()
        self.mem._apply(ns, page, self._rule_md(rid, text, source, created, valid_to, sup, support,
                                                json.loads(evidence), bool(private)), author=self.agent)

    def rule_check(self, text: str, threshold: float = CONFLICT_SIM) -> list[dict]:
        """Active rules of the caller's namespace similar enough to `text` to be a possible conflict."""
        with LOCK:
            v = embed([text])[0]
            con = self._db()
            rows = con.execute("select id, text, vec, support from rule where ns = ? and valid_to is null",
                               (self.agent,)).fetchall()
            con.close()
        out = []
        for rid, rtext, blob, support in rows:
            sim = float(np.frombuffer(blob, dtype="float32") @ v)
            if sim >= threshold:
                out.append({"id": rid, "text": rtext, "similarity": round(sim, 3), "support": support})
        return sorted(out, key=lambda x: -x["similarity"])

    def rule_add(self, text: str, source: str, supersedes: list[int] | None = None,
                 threshold: float = CONFLICT_SIM, private: bool = False) -> dict:
        """Rule pages are ordinary wiki pages: agents allowed to read this wiki can see them unless private."""
        if not text.strip() or not source.strip():
            raise ValueError("a rule needs text and a source")
        with LOCK:
            cands = self.rule_check(text, threshold)
            con = self._db()
            dup = next((c for c in cands if c["similarity"] >= DUPLICATE_SIM), None)
            if dup and not supersedes:                    # same rule again: more support, no new row
                ev = json.loads(con.execute("select evidence from rule where id = ?", (dup["id"],)).fetchone()[0])
                ev.append(source)
                con.execute("update rule set support = support + 1, evidence = ? where id = ?", (json.dumps(ev), dup["id"]))
                con.commit()
                self._write_rule_page(con, dup["id"])
                con.close()
                return {"status": "duplicate", "id": dup["id"], "support": dup["support"] + 1, "conflicts": []}
            now = time.time()
            cur = con.execute("insert into rule(ns, page, text, source, created, evidence, vec, private) "
                              "values (?,?,?,?,?,?,?,?)",
                              (self.agent, "", text.strip(), source.strip(), now, json.dumps([source.strip()]),
                               embed([text])[0].astype("float32").tobytes(), int(private)))
            rid = cur.lastrowid
            con.execute("update rule set page = ? where id = ?", (f"wiki/rules/rule-{rid}.md", rid))
            closed = []
            for old in supersedes or []:
                row = con.execute("select ns, valid_to from rule where id = ?", (old,)).fetchone()
                if not row or row[0] != self.agent:
                    con.rollback(); con.close()
                    raise Denied(f"rule {old} is not one of {self.agent}'s rules")
                if row[1] is None:
                    con.execute("update rule set valid_to = ?, superseded_by = ? where id = ?", (now, rid, old))
                    closed.append(old)
            con.commit()
            self._write_rule_page(con, rid)
            for old in closed:
                self._write_rule_page(con, old)
            con.close()
            conflicts = [c for c in cands if c["id"] not in closed]
            return {"status": "added", "id": rid, "page": f"wiki/rules/rule-{rid}.md", "superseded": closed,
                    "conflicts": conflicts}

    def rules(self, include_superseded: bool = False) -> list[dict]:
        con = self._db()
        q = "select id, text, source, created, valid_to, superseded_by, support from rule where ns = ?"
        rows = con.execute(q + ("" if include_superseded else " and valid_to is null") + " order by id",
                           (self.agent,)).fetchall()
        con.close()
        return [{"id": i, "text": t, "source": s, "created": c, "valid_to": v, "superseded_by": sb, "support": n}
                for i, t, s, c, v, sb, n in rows]

    def rebuild_rules(self) -> int:
        """Re-derive the rule rows of this namespace from wiki/rules/*.md (Markdown is the source of truth)."""
        with LOCK:
            con = self._db()
            con.execute("delete from rule where ns = ?", (self.agent,))
            n = 0
            for p in sorted((pages_dir(self.root, self.agent) / "rules").glob("rule-*.md")):
                t = p.read_text()
                fm = front_matter(t)
                rest = t[FRONT.match(t).end():]
                body, _, srcs = rest.split("\n\n", 1)[1].rpartition("\n\n## Sources\n\n")  # after "# Rule N"
                body = body.strip()
                ev = [l[2:] for l in srcs.splitlines() if l.startswith("- ")]
                ts = lambda s: calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%S")) if s else None   # stored as UTC
                con.execute("insert into rule(id, ns, page, text, source, created, valid_to, superseded_by, support, "
                            "evidence, vec, private) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                            (int(fm["rule_id"]), self.agent, f"wiki/rules/{p.name}", body, fm["source"],
                             ts(fm["created"]), ts(fm["valid_to"]), int(fm["superseded_by"]) if fm["superseded_by"] else None,
                             int(fm["support"]), json.dumps(ev), embed([body])[0].astype("float32").tobytes(),
                             int(is_private(f"wiki/rules/{p.name}", t))))
                n += 1
            con.commit(); con.close()
            return n

    # ---------- facts ----------
    def fact_record(self, key: str, value: str, source: str, as_of: str, quote: str = "") -> dict:
        """Record a value for `key` dated `as_of` (YYYY-MM-DD).
        - same value and date as a stored row, or a repeat of the current value: support + 1 (an earlier date for
          the current value moves its start back);
        - otherwise a new row. Validity windows are then recomputed from the dates: each row is valid until the
          next row's as_of, so a late older value lands in history without overlapping its neighbours."""
        if not (isinstance(as_of, str) and as_of.isascii() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of)):
            raise ValueError("as_of is YYYY-MM-DD")
        try:
            datetime.date.fromisoformat(as_of)
        except ValueError:
            raise ValueError(f"as_of is not a real date: {as_of}") from None
        if not source.strip():
            raise ValueError("a fact needs a source")
        ev = {"source": source, "quote": quote, "as_of": as_of}
        norm = lambda x: x.strip().lower()
        with LOCK:
            con = self._db()
            rows = con.execute("select id, value, as_of, evidence, valid_to from fact where ns = ? and key = ? "
                               "order by as_of, id", (self.agent, key)).fetchall()
            cur = next((r for r in rows if r[4] is None), None)
            same = next((r for r in rows if norm(r[1]) == norm(value) and r[2] == as_of), None)
            if same is None and cur and norm(cur[1]) == norm(value) and \
                    not any(r[2] < cur[2] and r[2] >= as_of for r in rows if r[0] != cur[0]):
                same = cur                                  # repeat of the current value (no other value in between)
            if same:
                con.execute("update fact set support = support + 1, evidence = ?, as_of = min(as_of, ?) where id = ?",
                            (json.dumps(json.loads(same[3]) + [ev]), as_of, same[0]))
                status, new_id = "supported", same[0]
            else:
                new_id = con.execute("insert into fact(ns, key, value, as_of, evidence, created) values (?,?,?,?,?,?)",
                                     (self.agent, key, value, as_of, json.dumps([ev]), time.time())).lastrowid
                status = None
            ordered = con.execute("select id, as_of from fact where ns = ? and key = ? order by as_of, id",
                                  (self.agent, key)).fetchall()
            for (rid, _), nxt in zip(ordered, ordered[1:] + [None]):
                con.execute("update fact set valid_to = ? where id = ?", (nxt[1] if nxt else None, rid))
            if status is None:
                status = "new" if not rows else ("updated" if ordered[-1][0] == new_id else "history")
            con.commit(); con.close()
        return {"status": status, **self.fact_current(key)}

    # ---------- ingest: sources, page edits, index, log, checks (own wiki only) ----------
    def _raw(self) -> Path:
        return raw_dir(self.root, self.agent)

    def _source_rel(self, path: str) -> Path:
        if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
            raise ValueError("source paths are relative to raw/, e.g. papers/2401.00001.md")
        parts = path.split("/")
        if any(x in ("", ".", "..") or x.startswith(".") for x in parts):
            raise ValueError("source paths are relative to raw/, without '..' or dot-folders")
        return Path(*parts)

    def _readable_source(self, from_file: str) -> Path:
        """from_file may name a file the agent downloaded: under ~/Downloads, ~/Desktop, ~/Documents, the system
        temp folder or a folder listed in AGENTKNOWLEDGE_SOURCE_DIRS (os.pathsep-separated), never inside a dot-folder
        (secrets, tokens, agent state), never in the memory root or in a vault it links to (other agents' pages,
        private notes and souls go through memory_get, which enforces the rules). Paths compare case-insensitively."""
        f = Path(from_file).expanduser()
        if not f.is_absolute():
            raise ValueError("from_file must be an absolute path")
        real = f.resolve()
        if not real.is_file():
            raise ValueError("from_file must be an existing file")

        def under(base: Path):
            a, b = str(real).casefold(), str(base.resolve()).casefold().rstrip("/")
            return tuple(x for x in a[len(b):].split("/") if x) if a == b or a.startswith(b + "/") else None

        denied = [self.root] + [self.root / ns for ns in self.mem.namespaces()]
        if any(under(d) is not None for d in denied):
            raise Denied("from_file may not read the memory root or a vault; use memory_get for pages")
        extra = [Path(x).expanduser() for x in os.environ.get("AGENTKNOWLEDGE_SOURCE_DIRS", "").split(os.pathsep) if x.strip()]
        bases = [HOME / x for x in ("Downloads", "Desktop", "Documents")] + extra + \
            [Path(tempfile.gettempdir()), Path("/tmp")]
        rel = next((r for r in map(under, bases) if r is not None), None)
        if rel is None:
            raise Denied("from_file must be under ~/Downloads, ~/Desktop, ~/Documents, a temp folder or AGENTKNOWLEDGE_SOURCE_DIRS")
        if any(x.startswith(".") for x in rel):
            raise Denied("from_file may not read dot-folders")
        return real

    def source_add(self, path: str, text: str | None = None, from_file: str | None = None) -> dict:
        """File a source in raw/<path>. Sources are immutable: the same content again is a no-op, different
        content at an existing path is refused, and content already filed elsewhere in raw/ is reported."""
        if (text is None) == (from_file is None):
            raise ValueError("give exactly one of text or from_file")
        if from_file is not None:
            f = self._readable_source(from_file)
            if f.stat().st_size > SOURCE_MAX_BYTES:
                raise ValueError(f"source over {SOURCE_MAX_BYTES} bytes")
            data = f.read_bytes()
        else:
            if not text.strip():
                raise ValueError("text is empty (raw/ is immutable, so an empty source would block the path)")
            data = text.encode()
            if len(data) > SOURCE_MAX_BYTES:
                raise ValueError(f"source over {SOURCE_MAX_BYTES} bytes")
        rel = self._source_rel(path)
        sha = hashlib.sha256(data).hexdigest()
        with LOCK:
            raw = self._raw()
            dest = raw / rel
            if not _inside(dest, raw):
                raise Denied("raw/ paths may not go through links")
            if dest.exists():
                if hashlib.sha256(dest.read_bytes()).hexdigest() == sha:
                    return {"status": "exists", "path": f"raw/{rel.as_posix()}", "sha256": sha}
                raise Denied(f"raw/{rel.as_posix()} already exists with other content (sources are immutable)")
            dup = self._source_shas().get(sha)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not _inside(dest, raw):
                raise Denied("raw/ paths may not go through links")
            with open(dest, "xb") as fh:           # never overwrite, even in a race
                fh.write(data)
            return {"status": "filed", "path": f"raw/{rel.as_posix()}", "sha256": sha, "bytes": len(data),
                    "same_content_as": dup}

    def _source_files(self):
        r = self._raw()
        if not r.is_dir():
            return
        for dirpath, dirnames, filenames in __import__("os").walk(r, followlinks=False):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                f = Path(dirpath) / fn
                if not fn.startswith(".") and f.is_file() and not f.is_symlink():
                    yield "raw/" + f.relative_to(r).as_posix(), f

    def _source_shas(self) -> dict[str, str]:
        """sha256 -> first raw/ path, with a stat-keyed cache so a big raw/ is hashed once."""
        cache_f = self.root / ".index" / f"{self.agent}.sources.json"
        try:
            cache = json.loads(cache_f.read_text())
        except (OSError, ValueError):
            cache = {}
        new, out = {}, {}
        for rel, f in self._source_files():
            st = f.stat()
            key = [st.st_mtime_ns, st.st_size]
            old = cache.get(rel)
            if old and old[:2] == key:
                sha = old[2]
            elif st.st_size <= SOURCE_MAX_BYTES:
                sha = hashlib.sha256(f.read_bytes()).hexdigest()
            else:
                continue
            new[rel] = key + [sha]
            out.setdefault(sha, rel)
        if new != cache:
            tmp = cache_f.with_name(f".{cache_f.name}.tmp")
            tmp.write_text(json.dumps(new))
            os.replace(tmp, cache_f)
        return out

    def source_list(self, prefix: str = "", limit: int = 500) -> dict:
        prefix = prefix[4:] if prefix.startswith("raw/") else prefix
        files = sorted(({"path": rel, "bytes": f.stat().st_size} for rel, f in self._source_files()
                        if rel[4:].startswith(prefix)), key=lambda x: x["path"])
        return {"sources": files[:limit], "total": len(files), "truncated": len(files) > limit}

    def source_get(self, path: str) -> dict:
        rel = self._source_rel(path[4:] if path.startswith("raw/") else path)
        f = self._raw() / rel
        if not f.is_file() or not _inside(f, self._raw()):
            raise KeyError(f"no source raw/{rel.as_posix()}")
        data = f.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"path": f"raw/{rel.as_posix()}", "binary": True, "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()}
        return {"path": f"raw/{rel.as_posix()}", "text": text[:GET_CAP], "truncated": len(text) > GET_CAP}

    def wiki_list(self, prefix: str = "wiki/", limit: int = 3000) -> dict:
        out = []
        for rel, p in list_pages(self.root, self.agent):
            if rel.startswith(prefix):
                head = p.read_text(errors="replace")[:4000]
                title = next((l[2:].strip() for l in head.splitlines() if l.startswith("# ")), rel)
                out.append({"page": rel, "title": title, "bytes": p.stat().st_size})
        return {"pages": out[:limit], "total": len(out), "truncated": len(out) > limit}

    def wiki_rules(self) -> dict:
        """The wiki's own CLAUDE.md (schema, page format, ingest workflow) and its index.md."""
        out = {}
        for name, f in (("claude_md", vault_dir(self.root, self.agent) / "CLAUDE.md"),
                        ("index_md", special_file(self.root, self.agent, "index.md"))):
            t = f.read_text(errors="replace") if f.is_file() else ""
            out[name] = t[:GET_CAP]
            out[name + "_truncated"] = len(t) > GET_CAP
        if not out["claude_md"]:                  # e.g. a linked vault without its own rules: use the defaults
            from .init import WIKI_RULES
            out["claude_md"], out["claude_md_default"] = WIKI_RULES, True
        return out

    def _own_page(self, page: str) -> str:
        """The full path of an own page given by it (kept as it is, the page may not exist yet) or by its file
        name or the end of its path, matched as links are. Refused when no page, or more than one, has that name."""
        if is_page_rel(self.root, self.agent, page):
            return page
        hits = []
        if isinstance(page, str):
            name = re.sub(r"\A(?i:wiki/)|(?i:\.md)\Z", "", page)    # literal: "c#" is c#.md, not c.md#heading
            if f"{name}.md".lower() not in NOT_PAGES:        # "index" is the catalogue, not some folder's index.md
                hits = self._resolver([r for r, _ in list_pages(self.root, self.agent)])(name)
        if len(hits) > 1:
            raise ValueError(f"{page!r} names {len(hits)} pages: {', '.join(hits)}; give the full path")
        if not hits:
            raise ValueError(f"not a page: {page!r}; give the path wiki/<folder>/<slug>.md or the name of a page you have")
        return hits[0]

    def page_patch(self, page: str, old: str, new: str) -> dict:
        """Replace one exact, unique passage of an own page (like an editor's find-and-replace). Line endings and
        bytes outside the passage are kept as they are."""
        if not old:
            raise ValueError("old must be a non-empty exact passage")
        page = self._own_page(page)
        with LOCK:
            p = safe_page_file(self.root, self.agent, page)
            if not p.is_file():
                raise KeyError(f"no page {page}")
            try:
                text = p.read_bytes().decode("utf-8")
            except UnicodeDecodeError as e:
                raise ValueError(f"{page} is not UTF-8; edit it by hand") from e
            n = text.count(old)
            if n != 1:
                raise ValueError(f"old passage found {n} times; it must match exactly once")
            return self.mem.write(page, text.replace(old, new, 1))

    # links: [[target]], [[target|alias]], [[target\|alias]] (in tables), [[target#heading]], [[target.md]]
    @staticmethod
    def _link_target(inner: str) -> str:
        t = re.split(r"\\?\||#", inner, maxsplit=1)[0].strip().replace("\\", "")
        t = t[:-3] if t.lower().endswith(".md") else t
        return t[5:] if t.lower().startswith("wiki/") else t

    def _resolver(self, rels: list[str]):
        """Obsidian-style: a link names a page by its path, a path suffix, or its file name (if unique)."""
        paths = {r[5:-3].lower(): r for r in rels}
        by_stem: dict[str, list[str]] = {}
        for r in rels:
            by_stem.setdefault(Path(r).stem.lower(), []).append(r)

        def resolve(target: str) -> list[str]:
            t = target.strip("/").lower()
            if t in paths:
                return [paths[t]]
            if "/" not in t:
                return by_stem.get(t, [])
            return [r for p, r in paths.items() if p.endswith("/" + t)]
        return resolve

    @staticmethod
    def _read_lines(f: Path):
        """Lines split on newline only (other separators inside a line are content), and the file's line ending."""
        if not f.is_file():
            return [], "\n"
        try:
            t = f.read_bytes().decode("utf-8")
        except UnicodeDecodeError as e:
            raise ValueError(f"{f.name} is not UTF-8; fix it by hand") from e
        nl = "\r\n" if "\r\n" in t else "\n"
        t = t.replace("\r\n", "\n").rstrip("\n")
        return (t.split("\n") if t else []), nl

    @staticmethod
    def _write_lines(f: Path, lines, nl: str):
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".{f.name}.tmp")
        tmp.write_bytes((nl.join(lines) + nl).encode())
        os.replace(tmp, f)

    def index_update(self, page: str, line: str, section: str = "") -> dict:
        """Add or replace the index.md entry for a page. `line` is one line (a list item or a table row) whose
        first link names the page ([[slug]], [[folder/slug]] or [[folder/slug|alias]]). The existing entry is the
        list item or table row whose first link names that page; prose lines are never touched. With no entry,
        the line goes at the end of `section` (heading text) or of the file."""
        if not isinstance(line, str) or len(line.strip().splitlines()) != 1:
            raise ValueError("line must be exactly one line")
        line = line.strip()
        page = self._own_page(page)
        rels = [r for r, _ in list_pages(self.root, self.agent)]
        if page not in rels:
            rels.append(page)
        resolve = self._resolver(rels)
        first = LINK.search(line)
        if not first or resolve(self._link_target(first.group(1))) != [page]:
            raise ValueError(f"the line's first link must name {page} unambiguously, e.g. [[{page[5:-3]}]]")
        if not LIST_LINE.match(line):
            line = "- " + line
        with LOCK:
            f = special_file(self.root, self.agent, "index.md")
            lines, nl = self._read_lines(f)
            lines = lines or ["# Index", ""]
            hits = []
            for i, l in enumerate(lines):
                m = LINK.search(l)
                if LIST_LINE.match(l) and m and resolve(self._link_target(m.group(1))) == [page]:
                    hits.append(i)
            if len(hits) > 1:
                raise ValueError(f"index.md has {len(hits)} entries for {page} (lines "
                                 f"{', '.join(str(i + 1) for i in hits)}); fix them by hand")
            if hits:
                q = QUOTE.match(lines[hits[0]])
                if q and not QUOTE.match(line):              # keep the entry inside its callout
                    line = q.group(0) + line
                lines[hits[0]] = line
                status = "replaced"
            else:
                at = len(lines)
                if section:
                    want = section.strip().lstrip("#").strip().lower()
                    hs = [i for i, l in enumerate(lines) if l.startswith("#") and l.lstrip("#").strip().lower() == want]
                    if not hs:
                        raise ValueError(f"no heading {section!r} in index.md")
                    at = next((i for i in range(hs[0] + 1, len(lines)) if lines[i].startswith("#")), len(lines))
                    while at > hs[0] + 1 and not lines[at - 1].strip():
                        at -= 1
                lines.insert(at, line)
                status = "added"
            self._write_lines(f, lines, nl)
            return {"status": status, "page": page, "line": (hits[0] if hits else at) + 1,
                    "file": f.relative_to(vault_dir(self.root, self.agent)).as_posix()}

    def log_append(self, entry: str) -> dict:
        """Append an entry to log.md. It must start with a '## [YYYY-MM-DD] <op> | <title>' line (a time after
        the date, as in '## [2026-10-12 00:32] ...', is fine)."""
        if not re.match(r"## \[\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?\] \S", entry or ""):
            raise ValueError("entry must start with '## [YYYY-MM-DD] <op> | <title>'")
        with LOCK:
            f = special_file(self.root, self.agent, "log.md")
            lines, nl = self._read_lines(f)
            lines = (lines or ["# Log"]) + [""] + entry.strip("\n").replace("\r\n", "\n").split("\n")
            self._write_lines(f, lines, nl)
            return {"status": "appended", "file": f.relative_to(vault_dir(self.root, self.agent)).as_posix()}

    def wiki_check(self, limit: int = 50) -> dict:
        """Link and format checks: [[links]] that name no page, pages nothing links to (index.md counts), and,
        when the wiki's CLAUDE.md asks for them, pages without '## Sources' or a '# ' title. Links in code,
        links to attachments (.png, .svg, .pdf, .excalidraw ...) and to index/log/CLAUDE or raw/ files are fine."""
        pages = list_pages(self.root, self.agent)
        rels = [r for r, _ in pages]
        resolve = self._resolver(rels)
        vault = vault_dir(self.root, self.agent)
        rules_f = vault / "CLAUDE.md"
        rules = rules_f.read_text(errors="replace") if rules_f.is_file() else ""
        need_sources = "## Sources" in rules
        need_title = "# Page Title" in rules or "# Title" in rules
        inbound = {r: 0 for r in rels}
        no_sources, no_title, broken = [], [], []
        idx = special_file(self.root, self.agent, "index.md")
        texts = [(rel, p.read_text(errors="replace")) for rel, p in pages]
        for src, t in texts + ([("index.md", idx.read_text(errors="replace"))] if idx.is_file() else []):
            for m in LINK.finditer(CODE.sub("", t)):
                target = self._link_target(m.group(1))
                low = target.lower()
                if not low:
                    continue
                hit = resolve(target)
                suffix = Path(low).suffix[1:]
                if hit:
                    for r in hit:
                        if r != src:
                            inbound[r] += 1
                elif (re.fullmatch(r"[a-z][a-z0-9]{0,9}", suffix) and suffix != "md") or Path(low).name in ("index", "log", "claude", "agents") \
                        or low.startswith("raw/") or (".." not in low.split("/")
                                                   and _inside(vault / (target + ".md"), vault)
                                                   and (vault / (target + ".md")).is_file()):
                    continue                                   # attachment, special file or source, not a page
                else:
                    broken.append({"page": src, "link": m.group(1)})
        for rel, t in texts:
            if need_sources and not re.search(r"^## Sources\s*$", t, re.M):
                no_sources.append(rel)
            if need_title and not (re.search(r"^# \S", t, re.M) or re.search(r"^title:", t[:2000], re.M)):
                no_title.append(rel)
        orphans = [r for r in rels if inbound[r] == 0]
        problems = len(no_sources) + len(no_title) + len(broken) + len(orphans)
        return {"pages": len(pages), "problems": problems, "ok": problems == 0,
                "checks": {"sources": need_sources, "title": need_title, "links": True, "orphans": True},
                "missing_sources": no_sources[:limit], "missing_title": no_title[:limit],
                "broken_links": broken[:limit], "orphans": orphans[:limit]}

    # ---------- search cache ----------
    def _page_sha(self, rel: str) -> str | None:
        """sha256 of one non-private Markdown page under the caller's wiki/, or None (missing, outside wiki/, private)."""
        if not isinstance(rel, str) or not rel or "\\" in rel or rel.startswith("/"):
            return None
        rel = rel.split(":", 1)[1] if rel.startswith(self.agent + ":") else rel
        if not is_page_rel(self.root, self.agent, rel):
            return None
        wiki = pages_dir(self.root, self.agent).resolve()
        p = page_file(self.root, self.agent, rel).resolve()
        if wiki not in p.parents or p.suffix != ".md" or not p.is_file():
            return None
        data = p.read_bytes()
        if is_private("wiki/" + p.relative_to(wiki).as_posix(), data.decode("utf-8", "replace")):
            return None                                # private pages never back a cache entry
        return hashlib.sha256(data).hexdigest()

    def _seen_before(self, question: str) -> bool:
        """Log this question (its embedding only) and say whether this agent asked one this close before."""
        v = embed([question.strip()])[0]
        now = time.time()
        with LOCK:
            con = self._db()
            con.execute("delete from asked where ns = ? and at < ?", (self.agent, now - ASKED_DAYS * 86400))
            rows = con.execute("select vec from asked where ns = ? and at <= ?",
                               (self.agent, now - ASKED_GAP_MIN * 60)).fetchall()
            seen = any(float(np.frombuffer(r[0], dtype="float32") @ v) >= ASKED_SIM for r in rows)
            con.execute("insert into asked(ns, at, vec) values (?,?,?)", (self.agent, now, v.astype("float32").tobytes()))
            con.execute("delete from asked where ns = ? and id not in (select id from asked where ns = ? "
                        "order by at desc, id desc limit ?)", (self.agent, self.agent, ASKED_MAX))
            con.commit(); con.close()
        return seen

    def cache_save(self, question: str, answer: str, pages: list[str], ttl_days: float = CACHE_TTL_DAYS) -> dict:
        """Save one search result. Every source page must exist in the caller's own wiki; its hash is stored
        so a later change to the page drops the entry. An identical question replaces its old entry."""
        q, a = (question or "").strip(), (answer or "").strip()
        if not q or not a:
            raise ValueError("a cache entry needs a question and an answer")
        if not pages or len(pages) > CACHE_MAX_PAGES:
            raise ValueError(f"give 1 to {CACHE_MAX_PAGES} source pages")
        if not 0 < ttl_days <= 90:
            raise ValueError("ttl_days must be between 0 and 90")
        srcs = []
        for rel in dict.fromkeys(pages):
            h = self._page_sha(rel)
            if h is None:
                raise ValueError(f"source page not found in your wiki: {rel}")
            srcs.append({"page": rel.split(":", 1)[1] if rel.startswith(self.agent + ":") else rel, "sha": h})
        now = time.time()
        vec = embed([q])[0].astype("float32").tobytes()
        with LOCK:
            con = self._db()
            con.execute("delete from search_cache where ns = ? and question = ?", (self.agent, q))
            cid = con.execute("insert into search_cache(ns, question, answer, sources, created, expires, vec) "
                              "values (?,?,?,?,?,?,?)", (self.agent, q, a, json.dumps(srcs), now,
                                                         now + ttl_days * 86400, vec)).lastrowid
            con.commit(); con.close()
        return {"status": "saved", "id": cid, "pages": [s["page"] for s in srcs],
                "expires": datetime.datetime.fromtimestamp(now + ttl_days * 86400, datetime.timezone.utc).strftime("%Y-%m-%d")}

    def cache_lookup(self, question: str, k: int = 3, min_sim: float = CACHE_MIN_SIM) -> dict:
        """Earlier questions close in meaning, with their answers and sources. Expired entries are deleted.
        Entries whose source pages changed or vanished are deleted too and reported once in `outdated` (old answer
        plus changed pages, at most k), never as an answer. With no entries the embedding model is not loaded."""
        q = (question or "").strip()
        if not q:
            raise ValueError("empty question")
        now = time.time()
        con = self._db()
        try:
            empty = not con.execute("select 1 from search_cache where ns = ? limit 1", (self.agent,)).fetchone()
        finally:
            con.close()
        if empty:
            return {"candidates": [], "miss": True, "dropped_expired": 0, "dropped_stale": 0, "outdated": []}
        v = embed([q])[0]                             # outside the lock: a model load does not stall other calls
        with LOCK:
            con = self._db()
            rows = con.execute("select id, question, answer, sources, created, expires, vec from search_cache "
                               "where ns = ?", (self.agent,)).fetchall()
            scored = sorted(((float(np.frombuffer(r[6], dtype="float32") @ v), r) for r in rows),
                            key=lambda x: -x[0])
            out, expired, stale, outdated = [], 0, 0, []
            for sim, (cid, cq, ca, srcs, created, expires, _) in scored:
                if sim < min_sim or len(out) >= k:
                    break
                if expires <= now:
                    con.execute("delete from search_cache where id = ?", (cid,)); expired += 1
                    continue
                src = json.loads(srcs)
                changed = [s["page"] for s in src if self._page_sha(s["page"]) != s["sha"]]
                if changed:
                    if len(outdated) >= k:                # report at most k; the rest wait for a later lookup
                        continue
                    con.execute("delete from search_cache where id = ?", (cid,)); stale += 1
                    outdated.append({"cached_question": cq, "old_answer": ca, "changed_pages": changed,
                                     "unchanged_pages": [s["page"] for s in src if s["page"] not in changed],
                                     "note": "source pages changed since this answer: read the changed pages "
                                             "and check the answer before using it, then cache_save again if this search said "
                                             "asked_before=true"})
                    continue
                con.execute("update search_cache set hits = hits + 1 where id = ?", (cid,))
                out.append({"id": cid, "cached_question": cq, "answer": ca, "pages": [s["page"] for s in src],
                            "similarity": round(sim, 3), "age_days": round((now - created) / 86400, 2)})
            con.commit(); con.close()
        return {"candidates": out, "miss": not out, "dropped_expired": expired, "dropped_stale": stale,
                "outdated": outdated}

    # ---- tables ----
    @staticmethod
    def _num(v):
        """The exact value of a number, or of plain decimal text ("2", "-1.5"); else None. Exact, so long IDs
        stay distinct. Text with commas, '_', exponents, leading or trailing zeros ("1,2", "1_1", "1E3", "007",
        "1.10"), over 30 digits, "NaN" and bools are words."""
        if isinstance(v, bool) or v is None:
            return None
        if isinstance(v, int):
            return Fraction(v)
        if isinstance(v, float):
            return Fraction(repr(v)) if math.isfinite(v) else None     # 0.1 equals "0.1"
        t = str(v).strip()
        return Fraction(t) if NUMBER_RE.fullmatch(t) else None

    @classmethod
    def _row_key(cls, v) -> str:
        """The stored form of a key value, matching how queries compare: 2, 2.0 and "2" are one key."""
        n = cls._num(v)
        return f"n:{n}" if n is not None else "s:" + str(v).strip().casefold()

    def _table_name(self, table: str) -> str:
        t = (table or "").strip()
        if not TABLE_RE.fullmatch(t):
            raise ValueError("a table name is lowercase letters, digits, '_' or '-' (up to 64), e.g. proteins")
        return t

    def table_add(self, table: str, rows: list[dict], key: str | None = None) -> dict:
        """Add rows (JSON objects of text, numbers, true/false or null) to one of your tables, made on first use.
        key names the column that identifies a row: a row whose key is already there replaces it."""
        t = self._table_name(table)
        if not isinstance(rows, list) or not rows or len(rows) > TABLE_MAX_ROWS:
            raise ValueError(f"give 1 to {TABLE_MAX_ROWS} rows")
        clean = []
        for r in rows:
            if not isinstance(r, dict) or not r or len(r) > TABLE_MAX_COLS:
                raise ValueError(f"each row is an object with 1 to {TABLE_MAX_COLS} columns")
            r = {c: v for c, v in r.items() if c != "_id"}   # the row id is the table's own; a queried row re-adds cleanly
            if not r:
                raise ValueError("a row needs at least one column besides _id")
            for c, v in r.items():
                if isinstance(v, float) and not math.isfinite(v) or isinstance(v, int) and abs(v) > 2 ** 63:
                    raise ValueError(f"column {c!r}: numbers must be finite and fit in 64 bits")
                if not isinstance(c, str) or not COLUMN_RE.fullmatch(c):
                    raise ValueError(f"bad column name {c!r}: letters, digits, space, '_', '.', '-' (up to 64)")
                if not (v is None or isinstance(v, (str, int, float, bool))):
                    raise ValueError(f"column {c!r}: values are text, numbers, true/false or null, not lists or objects")
            data = json.dumps(r, ensure_ascii=False, sort_keys=True)
            if len(data) > TABLE_ROW_CHARS:
                raise ValueError(f"a row is over {TABLE_ROW_CHARS} characters; keep long text in a wiki page")
            clean.append((r, data))
        if key is not None and not COLUMN_RE.fullmatch(key):
            raise ValueError(f"bad key column {key!r}")
        now = time.time()
        with LOCK:
            con = self._db()
            try:
                have = con.execute("select key from rtable where ns = ? and tbl = ?", (self.agent, t)).fetchone()
                if have is None:
                    con.execute("insert into rtable(ns, tbl, key, created) values (?,?,?,?)", (self.agent, t, key, now))
                    tkey = key
                else:
                    tkey = have[0]
                    if key is not None and key != tkey:
                        raise ValueError(f"table {t!r} has key {tkey!r}" if tkey else
                                         f"table {t!r} was made without a key; it can't get one later")
                added = replaced = 0
                for r, data in clean:
                    k = None
                    if tkey:
                        v = r.get(tkey)
                        if v is None or isinstance(v, bool) or str(v).strip() == "":
                            raise ValueError(f"every row needs a value in key column {tkey!r}; nothing was added")
                        k = self._row_key(v)
                        if con.execute("delete from record where ns = ? and tbl = ? and k = ?", (self.agent, t, k)).rowcount:
                            replaced += 1
                            added -= 1
                    con.execute("insert into record(ns, tbl, k, data, updated) values (?,?,?,?,?)",
                                (self.agent, t, k, data, now))
                    added += 1
                total = con.execute("select count(*) from record where ns = ? and tbl = ?", (self.agent, t)).fetchone()[0]
                con.commit()
            except BaseException:
                con.rollback()
                raise
            finally:
                con.close()
        return {"table": t, "key": tkey, "added": added, "replaced": replaced, "rows": total}

    def _match(self, row: dict, where: dict) -> bool:
        for col, cond in where.items():
            ops = cond if isinstance(cond, dict) else {"=": cond}
            if not ops:
                raise ValueError(f"the condition for {col!r} is empty; give an operator, e.g. {{\"=\": 2}}")
            have = row.get(col)
            for op, want in ops.items():
                if op not in TABLE_OPS:
                    raise ValueError(f"unknown operator {op!r}; use one of {', '.join(TABLE_OPS)}")
                if op == "in":
                    if not isinstance(want, list):
                        raise ValueError("'in' takes a list")
                    if not any(self._same(have, w) for w in want):
                        return False
                    continue
                if op == "contains":
                    if have is None or str(want).casefold() not in str(have).casefold():
                        return False
                    continue
                if op in ("=", "!="):
                    if self._same(have, want) == (op == "!="):
                        return False
                    continue
                a, b = self._num(have), self._num(want)        # < <= > >=: numbers as numbers, else text
                if have is None:
                    return False
                if a is not None and b is not None:
                    x, y = a, b
                elif a is None and b is None:
                    x, y = str(have).casefold(), str(want).casefold()
                else:
                    return False                               # a number and a word don't compare
                if not {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]:
                    return False
        return True

    def _same(self, a, b) -> bool:
        if a is None or b is None:
            return a is b
        if isinstance(a, bool) or isinstance(b, bool):         # true is not 1
            return isinstance(a, bool) and isinstance(b, bool) and a == b
        x, y = self._num(a), self._num(b)
        if x is not None and y is not None:
            return x == y
        return str(a).strip().casefold() == str(b).strip().casefold()

    def table_query(self, table: str, where: dict | None = None, sort: str | None = None, desc: bool = False,
                    limit: int = 50, offset: int = 0) -> dict:
        """Rows of one of your tables that match every condition in where, sorted, at most limit of them."""
        t = self._table_name(table)
        where = where or {}
        if not isinstance(where, dict):
            raise ValueError('where is an object, e.g. {"phase": {">=": 2}, "target": "KRAS"}')
        con = self._db()
        have = con.execute("select key from rtable where ns = ? and tbl = ?", (self.agent, t)).fetchone()
        rows = con.execute("select id, data from record where ns = ? and tbl = ? order by id",
                           (self.agent, t)).fetchall()
        con.close()
        if have is None:
            raise ValueError(f"no table {t!r}; table_list shows yours")
        found = []
        for rid, data in rows:
            r = json.loads(data)
            if self._match({**r, "_id": rid}, where):
                found.append({"_id": rid, **r})
        if sort:
            def order(r):
                v = r.get(sort)
                n = self._num(v)
                return (0, n, "") if n is not None else ((1, 0.0, str(v).casefold()) if v is not None else (2, 0.0, ""))
            present = [r for r in found if r.get(sort) is not None]
            present.sort(key=order, reverse=bool(desc))
            found = present + [r for r in found if r.get(sort) is None]     # rows without the column come last
        limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
        out, used = [], 0
        for r in found[offset:offset + limit]:
            n = len(json.dumps(r, ensure_ascii=False))
            if out and used + n > TABLE_OUT_CHARS:
                break
            out.append(r)
            used += n
        res = {"table": t, "key": have[0], "total": len(found), "returned": len(out), "offset": offset, "rows": out}
        if offset + len(out) < len(found):
            res["more"] = f"call again with offset={offset + len(out)} for the next rows"
        return res

    def table_list(self) -> dict:
        con = self._db()
        tabs = con.execute("select tbl, key from rtable where ns = ? order by tbl", (self.agent,)).fetchall()
        out = []
        for t, k in tabs:
            rows = con.execute("select data from record where ns = ? and tbl = ?", (self.agent, t)).fetchall()
            cols = {}
            for (d,) in rows:
                for c in json.loads(d):
                    cols[c] = cols.get(c, 0) + 1
            out.append({"table": t, "key": k, "rows": len(rows),
                        "columns": sorted(cols, key=lambda c: (-cols[c], c))[:TABLE_MAX_COLS]})
        con.close()
        return {"tables": out}

    def table_remove(self, table: str, where: dict | None = None, all_rows: bool = False) -> dict:
        """Remove the rows that match where (e.g. {"_id": 12} or {"name": "KRAS"}); all_rows=true empties and
        drops the table."""
        t = self._table_name(table)
        if not where and not all_rows:
            raise ValueError("give where to pick rows, or all_rows=true to drop the whole table")
        with LOCK:
            con = self._db()
            try:
                if con.execute("select 1 from rtable where ns = ? and tbl = ?", (self.agent, t)).fetchone() is None:
                    raise ValueError(f"no table {t!r}")
                if all_rows:
                    n = con.execute("delete from record where ns = ? and tbl = ?", (self.agent, t)).rowcount
                    con.execute("delete from rtable where ns = ? and tbl = ?", (self.agent, t))
                else:
                    if not isinstance(where, dict):
                        raise ValueError("where is an object")
                    rows = con.execute("select id, data from record where ns = ? and tbl = ?", (self.agent, t)).fetchall()
                    ids = [rid for rid, d in rows if self._match({**json.loads(d), "_id": rid}, where)]
                    con.executemany("delete from record where id = ?", [(i,) for i in ids])
                    n = len(ids)
                left = con.execute("select count(*) from record where ns = ? and tbl = ?", (self.agent, t)).fetchone()[0]
                con.commit()
            except BaseException:
                con.rollback()
                raise
            finally:
                con.close()
        return {"table": t, "removed": n, "rows": left, "dropped": bool(all_rows)}

    def fact_current(self, key: str) -> dict:
        con = self._db()
        rows = con.execute("select value, as_of, valid_to, support, evidence from fact where ns = ? and key = ? "
                           "order by as_of desc, id desc", (self.agent, key)).fetchall()
        con.close()
        hist = [{"value": v, "as_of": a, "valid_to": t, "support": s, "evidence": json.loads(e)} for v, a, t, s, e in rows]
        current = next((h for h in hist if h["valid_to"] is None), None)
        return {"key": key, "current": current, "history": hist, "miss": current is None}

    def fact_list(self, prefix: str = "", limit: int = 500) -> dict:
        """Your facts' current values, by key; prefix (e.g. "user.") keeps keys that start with it."""
        limit = max(1, min(limit, 2000))
        con = self._db()
        rows = con.execute("select key, value, as_of, support from fact where ns = ? and valid_to is null "
                           "and substr(key, 1, ?) = ? order by key limit ?",
                           (self.agent, len(prefix), prefix, limit + 1)).fetchall()
        con.close()
        out = [{"key": k, "value": v, "as_of": a, "support": s} for k, v, a, s in rows]
        return {"facts": out[:limit], "more": len(out) > limit}

    # ---------- persona and soul (read-only files written by the offline builder) ----------
    def _persona_file(self, *parts: str) -> dict:
        p = self.root / ".persona"
        for part in parts:
            p = p / part
        if not p.is_file():
            return {"text": "", "lines": 0, "miss": True}
        text = p.read_text(errors="replace")
        n = len(text.splitlines())
        if n > PERSONA_MAX_LINES or len(text.encode()) > PERSONA_MAX_BYTES:
            raise ValueError(f"{'/'.join(parts)} is over the cap ({n} lines, {len(text.encode())} bytes); shorten it")
        return {"text": text, "lines": n, "miss": False}

    def persona_get(self) -> dict:
        """The user's PERSONA.md and SOUL.md: the same for every agent."""
        return {"persona": self._persona_file("user", "PERSONA.md"), "soul": self._persona_file("user", "SOUL.md")}

    def soul_get(self) -> dict:
        """The caller's own SOUL.md."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", self.agent) or self.agent.startswith("."):
            raise ValueError("bad agent name")
        return {"agent": self.agent, **self._persona_file("agents", self.agent, "SOUL.md")}

    def persona_propose(self, target: str, claim: str, evidence: str) -> dict:
        """Queue a claim about the user ("user") or the caller itself ("self") for the user to review.
        It never edits a served file."""
        if target not in ("user", "self"):
            raise ValueError("target is 'user' or 'self'")
        claim, evidence = (claim or "").strip(), (evidence or "").strip()
        if not 10 <= len(claim) <= 300:
            raise ValueError("claim must be 10-300 characters")
        if not 5 <= len(evidence) <= 500:
            raise ValueError("evidence must say where the claim comes from (5-500 characters)")
        con = self._db()
        with con:
            pid = con.execute("insert into persona_proposal(ns, target, claim, evidence, created) values (?,?,?,?,?)",
                              (self.agent, target, claim, evidence, time.time())).lastrowid
        con.close()
        return {"id": pid, "queued": True, "note": "queued for the user to review; files unchanged"}
