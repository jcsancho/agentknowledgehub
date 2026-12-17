"""agentknowledgehub MCP server.

stdio (default, one agent per process, started by Claude Code / Codex / any MCP client):
    agentknowledgehub serve --root ~/.agentknowledgehub --agent me

HTTP (several agents share one process; identity from a bearer token per agent):
    agentknowledgehub tokens --root ~/.agentknowledgehub --agents research coding   # writes <root>/.index/tokens.json (0600)
    agentknowledgehub serve --root ~/.agentknowledgehub --http --port 8787
    client config: {"type": "http", "url": "http://127.0.0.1:8787/mcp", "headers": {"Authorization": "Bearer <token>"}}

No tool takes a caller identity as an argument; `target` in memory_propose names the wiki that receives the
proposal, never the caller. The server never calls a language model.
"""
from __future__ import annotations

import argparse
import json
import threading
import os
import re
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path

from pydantic import AnyHttpUrl

from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError

from . import fleet as fleetmem
from . import outputs as out
from .fleet import Denied, FleetMemory
from .service import MemoryService

SCOPE = "memory"
INGEST_PROMPT = """Ingest {source} into your wiki, using only this server's tools:
1. wiki_rules: read your wiki's CLAUDE.md (page format, folders, citation rules) and index.md. They win over this list.
2. Read the source yourself (fetch, read the PDF, transcribe) and file it with source_add (raw/ is immutable).
3. memory_search and wiki_list: find the pages it touches, so you update pages instead of duplicating them.
4. Write the summary page with memory_write (wiki/<folder>/<slug>.md, with a "## Sources" section citing raw/...).
   Update related pages with page_patch (one exact passage at a time) and link pages both ways with [[slug]].
5. index_update for every new page (one line with [[slug]] and a one-line description).
6. log_append: "## [YYYY-MM-DD] ingest | <source name>" then "- Created: ...", "- Updated: ...", "- Notes: ...".
7. wiki_check: fix every missing Sources section, broken link and new orphan you caused.
8. If a fact from the source is a dated value someone will ask for again, also fact_record it; if it sets a standing rule, rule_add it.
Pages you write are searchable at once; edits made outside the server are picked up within seconds."""


@contextmanager
def refusals():
    """Expected refusals reach the caller with their reason; anything else stays a generic crash."""
    try:
        yield
    except Denied as e:
        raise ToolError(f"denied: {e}") from e
    except (ValueError, KeyError, PermissionError) as e:
        raise ToolError(f"{type(e).__name__}: {e}") from e


class FileTokenVerifier(TokenVerifier):
    def __init__(self, tokens: dict[str, str]):
        self.tokens = dict(tokens)

    async def verify_token(self, token: str) -> AccessToken | None:
        agent = self.tokens.get(token)
        if agent is None:
            return None
        return AccessToken(token=token, client_id=agent, scopes=[SCOPE])


def load_tokens(root: Path) -> dict[str, str]:
    p = root / ".index" / "tokens.json"
    return json.loads(p.read_text()) if p.is_file() else {}


def make_tokens(root: Path, agents: list[str]) -> dict[str, str]:
    """New random token per agent (replaces the file). Creates each agent's wiki if missing."""
    from .init import ensure_root
    if not agents:
        raise SystemExit("name the agents: --agents research coding ...")
    for a in agents:
        ensure_root(root, check_agent(a))
    tokens = {f"mem-{a}-{secrets.token_urlsafe(18)}": a for a in agents}
    p = root / ".index" / "tokens.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.unlink(missing_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # never readable by others, even briefly
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(tokens, indent=1))
    return tokens


AGENT_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")


def check_agent(agent: str) -> str:
    if not AGENT_RE.fullmatch(agent or ""):
        raise SystemExit(f"bad agent name {agent!r}: letters, digits, '_', '.', '-' (not starting with '.' or '-')")
    return agent


def build(root: Path, tokens: dict[str, str] | None = None, port: int | None = None,
          agent: str | None = None) -> MCPServer:
    """agent set: stdio mode, every call acts as that agent. Else HTTP mode with token auth on `port`."""
    root = Path(root).resolve()
    who = ("Your identity is fixed by this server's configuration" if agent else "Your identity comes from your token")
    auth = {}
    if agent is None:
        url = f"http://127.0.0.1:{port}/mcp"
        auth = dict(token_verifier=FileTokenVerifier(tokens or {}),
                    auth=AuthSettings(issuer_url=AnyHttpUrl("http://127.0.0.1"), resource_server_url=AnyHttpUrl(url),
                                      required_scopes=[SCOPE], validate_token_resource=False))
    mcp = MCPServer(
        "agentknowledgehub",
        instructions=("Your agent's memory. At the start of a session call persona_get (who the user is) and soul_get (who you are). For a question, call memory_search first: it returns passages with their sections, "
                      "saved facts close to the question (`facts`: key, value, date; e.g. user.age for 'how old am I'), your "
                      "tables that share a word with it (`tables`, with a few matching rows: table_query for the rest), and any earlier "
                      "cached answer to the same question (use one only if its cached_question asks the same thing); a very close fresh "
                      "one comes alone (cache_only); if it is not what you asked, search again with cached=false. With a very close fact the "
                      "passages come as short rows (fact_first): check the fact is about what you asked, else memory_get a row's ref. If the passages do not "
                      "answer, rest only on a note marked unchecked or unverified, disagree, or do not name what was asked, read the pages "
                      "they point to with memory_get, and only then your wiki directly. cache_save an answer only when the search said "
                      "asked_before=true (a question that comes back) and you answered with confidence from passages or pages; never "
                      "an answer resting on an unchecked note or on passages that disagree, a 'not found', or one taken from the cache. "
                      "For many items with the same fields that you filter or count (a catalogue: proteins with target and "
                      "trial phase), keep rows in a table (table_add, table_query, table_list, table_remove) rather than "
                      "pages or facts. To add a new document or knowledge, use the `ingest` prompt (wiki_rules, source_add, "
                      "memory_write, page_patch, index_update, log_append, wiki_check). " + who +
                      "; you search your own wiki unless you pass scope."),
        **auth,
    )

    def svc() -> MemoryService:
        if agent is not None:
            return MemoryService(root, agent)
        tok = get_access_token()
        if tok is None:                       # cannot happen behind the auth middleware; refuse anyway
            raise PermissionError("no access token")
        return MemoryService(root, tok.client_id)

    @mcp.tool()
    def whoami() -> out.Whoami:
        """Your agent namespace (the wiki you own)."""
        return {"agent": svc().agent}

    @mcp.tool()
    def memory_search(query: str, scope: str = "own", mode: str = "full", k: int = 8,
                      include_superseded: bool = False, cached: bool = True) -> out.SearchResult:
        """Search memory. scope: "own" (default, your wiki), "all" (every wiki you may read, 3 hits each),
        or a comma-separated list of agent names. mode: "full" returns passages, each with the heading `section`
        around it; "index" returns short rows with a ref you pass to memory_get. Both also return `facts`: current
        fact values close to the question (your own facts; with a wider scope also those of agents you may read,
        each with its ns) and `tables`: your own tables whose name, a column or a cell shares a word with the
        question, with up to 3 matching rows (use table_query for the full answer; weak=true: only a column
        name matched). miss=true means no passage, fact or table (other than a weak one) was found.
        Own scope also returns `cached`: earlier answers to questions close in meaning (use one only if its
        cached_question asks the same thing as yours), and `outdated`: old answers whose source pages changed
        (read changed_pages and check before reusing; each is reported once). A fresh cached answer very close to
        your question comes alone (cache_only=true, no passages); if it is not what you asked, call again with
        cached=false. With a saved fact very close to it (own scope, full mode) you get the fact and short index
        rows instead of passages (fact_first=true); cached=false gives passages. facts_cut / tables_cut: there were
        more facts or rows than one search compares. Own scope also returns `asked_before`: true when you
        asked a question this close between 30 minutes and 30 days ago; only then is the answer worth a cache_save. A hit with `same_section_as: i` lies
        inside hit i's section. vectors_building: that index still answers partly by keyword."""
        sc = scope if scope in ("own", "all") else [s.strip() for s in scope.split(",") if s.strip()]
        with refusals():
            r = svc().search(query, scope=sc, mode=mode, k=max(1, min(k, 20)), include_superseded=include_superseded,
                             cached=bool(cached))
        for h in r.get("hits", []):                  # the passage is inside its section: send it once
            if "section" in h or "same_section_as" in h:
                h.pop("text", None)
        return r

    @mcp.tool()
    def memory_get(ref: str) -> out.Page:
        """Read one page ("wiki/x.md", "agent:wiki/x.md") or one chunk ("agent:wiki/x.md#12" from index mode)."""
        with refusals():
            return svc().get(ref)

    @mcp.tool()
    def memory_write(page: str, text: str) -> out.Written:
        """Write a Markdown page (wiki/**.md) in your own wiki; it is searchable at once. Empty text deletes it from search."""
        with refusals():
            return svc().write(page, text)

    @mcp.tool()
    def memory_propose(target: str, page: str, text: str) -> out.Proposed:
        """Propose a page for another agent's wiki (`target`). Only that agent can accept it."""
        with refusals():
            return svc().propose(target, page, text)

    @mcp.tool()
    def memory_pending() -> list[out.Proposal]:
        """Proposals waiting for your review."""
        with refusals():
            return svc().pending()

    @mcp.tool()
    def memory_review(proposal_id: int, accept: bool) -> out.Reviewed:
        """Accept or reject a proposal made to your wiki."""
        with refusals():
            return svc().review(proposal_id, accept)

    @mcp.tool()
    def rule_add(text: str, source: str, supersedes: list[int] | None = None, private: bool = False) -> out.RuleAdded:
        """Save a standing rule (stored as wiki/rules/rule-<id>.md, readable by agents allowed to read your wiki
        unless private=true). Returns similar active rules: possible duplicates or conflicts, you decide which.
        Pass `supersedes` (rule ids) to close older rules: they get valid_to and a link, never deleted."""
        with refusals():
            return svc().rule_add(text, source, supersedes=supersedes, private=private)

    @mcp.tool()
    def rule_list(include_superseded: bool = False) -> list[out.Rule]:
        """Your active rules (and superseded ones if asked)."""
        with refusals():
            return svc().rules(include_superseded)

    @mcp.tool()
    def fact_record(key: str, value: str, source: str, as_of: str, quote: str = "") -> out.FactRecorded:
        """Record a dated value (as_of YYYY-MM-DD) for a fact key, with its source and quote."""
        with refusals():
            return svc().fact_record(key, value, source, as_of, quote)

    @mcp.tool()
    def fact_current(key: str) -> out.Fact:
        """The current value of a fact key (exact, e.g. "user.age"), its date, support count and history.
        memory_search already returns facts close to a question; fact_list shows which keys exist."""
        with refusals():
            return svc().fact_current(key)

    @mcp.tool()
    def fact_list(prefix: str = "", limit: int = 500) -> out.FactList:
        """Your facts' keys with their current values and dates, sorted by key. prefix (e.g. "user.") keeps
        keys that start with it; `more` is true when limit (max 2000) cut the list."""
        with refusals():
            return svc().fact_list(prefix, limit)

    @mcp.tool()
    def table_add(table: str, rows: list[dict], key: str | None = None) -> out.TableAdded:
        """Add rows to one of your tables (made on first use), for many items with the same fields that you
        filter or count later, e.g. table "proteins" with rows {"name": "KRAS", "target": "GTPase", "phase": 2}.
        Values are text, numbers, true/false or null; up to 500 rows per call. key (set when the table is made,
        e.g. "name") identifies a row: adding a row with the same key replaces the old one. Long text belongs in
        a wiki page; dated single values in fact_record."""
        with refusals():
            return svc().table_add(table, rows, key)

    @mcp.tool()
    def table_query(table: str, where: dict | None = None, sort: str | None = None, desc: bool = False,
                    limit: int = 50, offset: int = 0) -> out.TableRows:
        """Rows of one of your tables. where holds conditions that must all match: {"target": "KRAS"} (equal;
        text ignores case; plain decimal text equals the number, "2" equals 2, but "007" and "1.10" are text), or {"phase": {">=": 2}} with operators = != < <= > >= contains in.
        sort names a column (desc=true for largest first). Returns total matches and at most limit rows (max
        200), each with its _id; `more` says how to get the next ones."""
        with refusals():
            return svc().table_query(table, where, sort, desc, limit, offset)

    @mcp.tool()
    def table_list() -> out.TableList:
        """Your tables: name, key column, row count and columns."""
        with refusals():
            return svc().table_list()

    @mcp.tool()
    def table_remove(table: str, where: dict | None = None, all_rows: bool = False) -> out.TableRemoved:
        """Remove rows from one of your tables that match where (same form as table_query, e.g. {"_id": 12});
        all_rows=true removes every row and the table itself."""
        with refusals():
            return svc().table_remove(table, where, all_rows)

    @mcp.tool()
    def cache_lookup(question: str, k: int = 3) -> out.CacheHits:
        """Look up earlier wiki searches before searching again. Returns up to k cached questions close in
        meaning, each with its answer, source pages and similarity. Use a candidate only if its cached_question
        asks the same thing as yours; otherwise search. memory_search already includes this. Entries whose source
        pages changed are removed and returned once under `outdated` (old answer + changed pages to re-check)."""
        with refusals():
            return svc().cache_lookup(question, k=max(1, min(k, 10)))

    @mcp.tool()
    def cache_save(question: str, answer: str, pages: list[str]) -> out.CacheSaved:
        """Save a question that comes back: call it only when memory_search returned asked_before=true and you
        answered from your wiki with confidence (from search passages or pages). Give the question, the answer and
        the wiki pages it came from (paths like wiki/x.md), so the next ask can skip the search. Don't save
        one-off questions, "not found" answers, answers taken from the cache, or answers that rest only on a note marked
        unchecked or unverified or on passages that disagree."""
        with refusals():
            return svc().cache_save(question, answer, pages)

    @mcp.tool()
    def persona_get() -> out.Persona:
        """Who the user is: their PERSONA.md (interests, projects, tools, workflows, rules) and SOUL.md (values,
        how they want to be talked to). Read it once at the start of a session. Use it for style, format and
        defaults; never as evidence for a factual conclusion."""
        with refusals():
            return svc().persona_get()

    @mcp.tool()
    def soul_get() -> out.Soul:
        """Your own SOUL.md: your mission, style, what works and the corrections the user gave you."""
        with refusals():
            return svc().soul_get()

    @mcp.tool()
    def persona_propose(target: str, claim: str, evidence: str) -> out.PersonaProposed:
        """Suggest a line about the user (target "user") or yourself ("self"), with where it comes from.
        It does not change the files: the builder adds a line only when two independent sources agree."""
        with refusals():
            return svc().persona_propose(target, claim, evidence)

    # ---- ingest (own wiki only) ----
    @mcp.tool()
    def wiki_rules() -> out.WikiRules:
        """Your wiki's CLAUDE.md (schema, page format, ingest workflow) and index.md. Read it before ingesting."""
        with refusals():
            return svc().wiki_rules()

    @mcp.tool()
    def wiki_list(prefix: str = "wiki/", limit: int = 3000) -> out.PageList:
        """List your wiki's pages (path, title, size) under a prefix such as "wiki/concepts/"."""
        with refusals():
            return svc().wiki_list(prefix, max(1, min(limit, 10000)))

    @mcp.tool()
    def source_add(path: str, text: str = "", from_file: str = "") -> out.SourceAdded:
        """File a source in your raw/ folder (path relative to raw/, e.g. "papers/2401.00001.md"). Pass the text,
        or from_file = an absolute path to a file you downloaded (under ~/Downloads, ~/Desktop,
        ~/Documents, a temp folder or a folder in AGENTKNOWLEDGE_SOURCE_DIRS; not dot-folders or the memory root); PDFs and other files are copied byte for byte.
        Sources are immutable: an existing path with other content is refused; same content is a no-op."""
        with refusals():
            if text and from_file:
                raise ValueError("give text or from_file, not both")
            if not text and not from_file:
                raise ValueError("give text or from_file")
            return svc().source_add(path, text=None if from_file else text, from_file=from_file or None)

    @mcp.tool()
    def source_list(prefix: str = "", limit: int = 500) -> out.SourceList:
        """List the files in your raw/ folder."""
        with refusals():
            return svc().source_list(prefix, max(1, min(limit, 5000)))

    @mcp.tool()
    def source_get(path: str) -> out.Source:
        """Read one of your sources ("raw/papers/x.md" or "papers/x.md"); binary files return size and sha256."""
        with refusals():
            return svc().source_get(path)

    @mcp.tool()
    def page_patch(page: str, old: str, new: str) -> out.Written:
        """Replace one exact passage of one of your pages (old must occur exactly once). Searchable at once.
        page is its path ("wiki/ideas/heron.md") or its name ("heron") if only one page has it."""
        with refusals():
            return svc().page_patch(page, old, new)

    @mcp.tool()
    def index_update(page: str, line: str, section: str = "") -> out.IndexUpdated:
        """Add or replace your index.md line for a page (its path, "wiki/ideas/heron.md", or its name, "heron", if
        only one page has it). The line must contain [[<page-slug>]]; an existing line
        with that link is replaced (also inside a > callout), else it is added at the end of `section` (heading text).
        For a new page always pass `section`: without it the line goes to the end of the file, often the wrong
        section. Read the headings with wiki_rules first."""
        with refusals():
            return svc().index_update(page, line, section)

    @mcp.tool()
    def log_append(entry: str) -> out.LogAppended:
        """Append an entry to your log.md, starting with '## [YYYY-MM-DD] <op> | <title>'."""
        with refusals():
            return svc().log_append(entry)

    @mcp.tool()
    def wiki_check(limit: int = 50) -> out.WikiCheck:
        """Check your wiki: pages missing '## Sources' or a title, broken [[links]], orphan pages."""
        with refusals():
            return svc().wiki_check(max(1, min(limit, 500)))

    @mcp.prompt()
    def ingest(source: str = "") -> str:
        """How to ingest a new source into your wiki through this server."""
        return INGEST_PROMPT.format(source=source or "the new source")

    return mcp


def _warm(root: Path, agents: list[str]):
    fleetmem.BACKGROUND = True                     # a missing index answers by keyword at once; vectors follow
    threading.Thread(target=fleetmem.model, name="embed-warmup", daemon=True).start()   # load the model early
    for ns in agents:
        FleetMemory(root, ns).index(ns).load()


def serve_stdio(root: Path, agent: str):
    root = Path(root).expanduser().resolve()
    check_agent(agent)
    from .init import ensure_root
    ensure_root(root, agent)                       # first run: create the agent's empty wiki
    _warm(root, [agent])
    build(root, agent=agent).run(transport="stdio")


def serve_http(root: Path, port: int):
    import uvicorn
    root = Path(root).expanduser().resolve()
    tokens = load_tokens(root)
    if not tokens:
        raise SystemExit(f"no tokens in {root / '.index' / 'tokens.json'}; run: agentknowledgehub tokens --root {root} --agents <names>")
    _warm(root, sorted({*tokens.values()}))
    app = build(root, tokens, port).streamable_http_app(host="127.0.0.1")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
