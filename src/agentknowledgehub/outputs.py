"""What each MCP tool returns, published as its output schema so scripts that call the tools (Codex code mode) know
the fields. Clients then get the result as compact JSON. Keys that are not always there are NotRequired, and a key
missing here still reaches the caller (extra="allow"); tests/test_outputs.py keeps these in step with service.py."""
from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, with_config
from typing_extensions import NotRequired, TypedDict      # typing's own TypedDict needs Python 3.12 for pydantic

shape = with_config(ConfigDict(extra="allow"))


@shape
class Whoami(TypedDict):
    agent: str


@shape
class Hit(TypedDict):
    ns: str
    page: str
    title: str
    score: float
    text: NotRequired[str]
    section: NotRequired[str]
    same_section_as: NotRequired[int]


@shape
class Row(TypedDict):
    ref: str
    ns: str
    page: str
    title: str
    snippet: str
    score: float


@shape
class CachedAnswer(TypedDict):
    id: int
    cached_question: str
    answer: str
    pages: list[str]
    similarity: float
    age_days: float


@shape
class OutdatedAnswer(TypedDict):
    cached_question: str
    old_answer: str
    changed_pages: list[str]
    unchanged_pages: list[str]
    note: str


@shape
class FactHit(TypedDict):
    ns: str
    key: str
    value: str
    as_of: str
    support: int
    similarity: float


@shape
class TableHit(TypedDict):
    table: str
    rows: int
    matched_columns: list[str]
    columns: list[str]
    matching_rows: list[dict[str, Any]]
    weak: NotRequired[bool]


@shape
class SearchResult(TypedDict):
    mode: str
    miss: bool
    facts: list[FactHit]
    tables: list[TableHit]
    hits: NotRequired[list[Hit]]
    rows: NotRequired[list[Row]]
    cached: NotRequired[list[CachedAnswer]]
    outdated: NotRequired[list[OutdatedAnswer]]
    asked_before: NotRequired[bool]
    cache_only: NotRequired[bool]
    fact_first: NotRequired[bool]
    facts_cut: NotRequired[bool]
    tables_cut: NotRequired[bool]
    note: NotRequired[str]
    namespaces: NotRequired[list[str]]
    ms: NotRequired[float]


@shape
class Page(TypedDict):
    ref: str
    ns: str
    page: str
    text: str
    truncated: NotRequired[bool]


@shape
class Written(TypedDict):
    status: str
    ns: str
    page: str
    author: str
    ms: float


@shape
class Proposed(TypedDict):
    status: str
    ns: str
    page: str
    id: int


@shape
class Proposal(TypedDict):
    id: int
    page: str
    text: str
    author: str
    created: float
    replaces_existing: bool


@shape
class Reviewed(TypedDict):
    status: str
    id: NotRequired[int]
    ns: NotRequired[str]
    page: NotRequired[str]
    author: NotRequired[str]
    ms: NotRequired[float]


@shape
class RuleMatch(TypedDict):
    id: int
    text: str
    similarity: float
    support: int


@shape
class RuleAdded(TypedDict):
    status: str
    id: int
    conflicts: list[RuleMatch]
    page: NotRequired[str]
    superseded: NotRequired[list[int]]
    support: NotRequired[int]


@shape
class Rule(TypedDict):
    id: int
    text: str
    source: str
    created: float
    valid_to: float | None
    superseded_by: int | None
    support: int


@shape
class FactVersion(TypedDict):
    value: str
    as_of: str
    valid_to: str | None
    support: int
    evidence: list[dict[str, Any]]


@shape
class Fact(TypedDict):
    key: str
    current: FactVersion | None
    history: list[FactVersion]
    miss: bool


@shape
class FactRecorded(TypedDict):
    status: str
    key: str
    current: FactVersion | None
    history: list[FactVersion]
    miss: bool


@shape
class FactRow(TypedDict):
    key: str
    value: str
    as_of: str
    support: int


@shape
class FactList(TypedDict):
    facts: list[FactRow]
    more: bool


@shape
class TableAdded(TypedDict):
    table: str
    key: str | None
    added: int
    replaced: int
    rows: int


@shape
class TableRows(TypedDict):
    table: str
    key: str | None
    total: int
    returned: int
    offset: int
    rows: list[dict[str, Any]]
    more: NotRequired[str]


@shape
class TableInfo(TypedDict):
    table: str
    key: str | None
    rows: int
    columns: list[str]


@shape
class TableList(TypedDict):
    tables: list[TableInfo]


@shape
class TableRemoved(TypedDict):
    table: str
    removed: int
    rows: int
    dropped: bool


@shape
class CacheHits(TypedDict):
    candidates: list[CachedAnswer]
    miss: bool
    dropped_expired: int
    dropped_stale: int
    outdated: list[OutdatedAnswer]


@shape
class CacheSaved(TypedDict):
    status: str
    id: int
    pages: list[str]
    expires: str


@shape
class ProfileFile(TypedDict):
    text: str
    lines: int
    miss: bool


@shape
class Persona(TypedDict):
    persona: ProfileFile
    soul: ProfileFile


@shape
class Soul(TypedDict):
    agent: str
    text: str
    lines: int
    miss: bool


@shape
class PersonaProposed(TypedDict):
    id: int
    queued: bool
    note: str


@shape
class WikiRules(TypedDict):
    claude_md: str
    claude_md_truncated: bool
    index_md: str
    index_md_truncated: bool
    claude_md_default: NotRequired[bool]


@shape
class PageInfo(TypedDict):
    page: str
    title: str
    bytes: int


@shape
class PageList(TypedDict):
    pages: list[PageInfo]
    total: int
    truncated: bool


@shape
class SourceAdded(TypedDict):
    status: str
    path: str
    sha256: str
    bytes: NotRequired[int]
    same_content_as: NotRequired[str | None]


@shape
class SourceInfo(TypedDict):
    path: str
    bytes: int


@shape
class SourceList(TypedDict):
    sources: list[SourceInfo]
    total: int
    truncated: bool


@shape
class Source(TypedDict):
    path: str
    text: NotRequired[str]
    truncated: NotRequired[bool]
    binary: NotRequired[bool]
    bytes: NotRequired[int]
    sha256: NotRequired[str]


@shape
class IndexUpdated(TypedDict):
    status: str
    page: str
    line: int
    file: str


@shape
class LogAppended(TypedDict):
    status: str
    file: str


@shape
class BrokenLink(TypedDict):
    page: str
    link: str


@shape
class WikiCheck(TypedDict):
    pages: int
    problems: int
    ok: bool
    checks: dict[str, bool]
    missing_sources: list[str]
    missing_title: list[str]
    broken_links: list[BrokenLink]
    orphans: list[str]
