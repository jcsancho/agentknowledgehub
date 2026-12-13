---
name: agent-knowledge
description: Use the agentknowledgehub MCP tools as long-term memory. Search memory before answering questions about the user's projects, past decisions, saved notes or facts; save new knowledge, dated facts and confident answers after the work. Use when the user says "remember", "what did we decide", "save this", "add this to my wiki/notes", asks about something from an earlier session, or wants a document or link ingested.
---

# Agent Knowledge Hub (agentknowledgehub)

The `agentknowledgehub` MCP server is your long-term memory on this machine: a Markdown wiki you own, a
facts table with dates and history, an answer cache, standing rules, and the user's profile.

## At the start of a session
Call `persona_get` (who the user is) and `soul_get` (your own mission and style) once. Use them for style
and defaults only, never as evidence. If the profile files are still the empty templates, tell the user
once where they are (`<memory folder>/.persona/`) so they can fill them in.

## Answering a question
1. `memory_search` first. It returns passages, saved facts close to the question (`facts`, e.g. `user.age`
   for "how old am I"), your tables that share a word with it (`tables`, a few rows: `table_query` for the
   rest) and any earlier cached answer to a question close in meaning. A very close fact comes alone
   with short page rows instead of passages (`fact_first`); if the fact is about something else, `memory_get`
   a row's ref or search again with `cached=false`.
   Use a cached answer only if its `cached_question` asks the same thing; otherwise search again with
   `cached=false`.
2. If the passages don't settle it, read the pages they point to with `memory_get`.
3. For a dated value ("the current X", "as of"), check `fact_current` with the fact key; `fact_list` shows
   which keys exist.
4. Only when `memory_search` returned `asked_before: true` (the question came back) and you answered with
   confidence from passages or pages, `cache_save` the question, answer and pages. Don't cache one-off questions, "not found" answers, answers taken from the cache, or answers resting on an unchecked note.

## Saving knowledge
- A new note or summary: `memory_write` a page under `wiki/` with a `# Title` and a `## Sources` section,
  then `index_update` (with `section`) and `log_append`.
- A change to an existing page: `page_patch` (one exact passage).
- Many items with the same fields that you will filter or count (a catalogue): `table_add` rows to a table
  (set `key`, e.g. "name", on first use so a repeat row updates), then `table_query` with `where` and `sort`.
- A dated fact someone will ask for again: `fact_record` (key, value, source, as_of YYYY-MM-DD, quote).
  A later `as_of` supersedes the old value; history is kept.
- A standing instruction from the user ("always…", "never…"): `rule_add` with where it came from.
- A whole document, paper or URL: follow the server's `ingest` prompt (wiki_rules → source_add →
  memory_write → page_patch → index_update → log_append → wiki_check).

## Privacy
Pages under `wiki/private/` or with `private: true` in front matter are never shown to other agents.
Other agents' wikis are closed unless the user lists you in `<memory folder>/.index/acl.json`; to add to
another agent's wiki use `memory_propose`, and its owner accepts or rejects with `memory_review`.
