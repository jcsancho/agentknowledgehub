# agentmemorymcp: persistent memory for AI agents

**A local MCP memory server for Claude Code, Codex and any MCP client.** Your agent gets long-term memory that
lives on your machine: a Markdown wiki it can read and write (or your existing Obsidian vault), semantic +
keyword search, versioned facts with dates and history, an answer cache that skips repeat searches, standing
rules, and a short profile of you. No cloud, no account, no API key, and the server never calls a language model.

- **Markdown is the source of truth.** Pages are plain `.md` files you can open, edit and version with git.
  Indexes are rebuilt from them.
- **Hybrid search.** SQLite FTS5 keyword search plus local `bge-small-en-v1.5` embeddings (fastembed, CPU).
  Results come back as passages with their section heading.
- **Facts with history.** `fact_record` keeps every dated value; `fact_current` returns the newest with its
  source, quote and support count.
- **Answer cache.** Earlier answers to questions close in meaning come back with their source pages, and are
  dropped automatically when a source page changes.
- **Several agents, one memory.** Each agent owns a wiki. Others can read it, or propose edits the owner
  reviews, only if you allow it in `acl.json`. Private pages never leave their owner.

Website: https://agentmemorymcp.com

## Install

Requirements: [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`), Python 3.10+
(uv installs it if needed). The first run downloads a ~65 MB embedding model to `~/.cache/agentmemorymcp/models`.

### Claude Code plugin

```
/plugin marketplace add <owner>/agentmemorymcp
/plugin install agentmemorymcp@agentmemorymcp
```

Or, on Claude Code 2.1.275 or later, in one step:

```
/plugin install agentmemorymcp --marketplace <owner>/agentmemorymcp
```

When installing, Claude Code asks for a **memory folder** (default `~/.agentmemorymcp`) and an **agent name**
(default `me`). The first start installs the Python packages and downloads the model, which can take a
minute or two: if `/mcp` shows the server as failed, wait and reconnect. Restart the session, then try: *"Remember that the Plover launch is on 14 March 2027"*, and in
a new session *"When is the Plover launch?"*. The plugin also adds an `agent-memory` skill that tells Claude
when to search, save and cache.

### Codex CLI

```
codex mcp add agentmemory -- uvx --from git+https://github.com/<owner>/agentmemorymcp agentmemorymcp serve --agent codex
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.agentmemory]
command = "uvx"
args = ["--from", "git+https://github.com/<owner>/agentmemorymcp", "agentmemorymcp", "serve", "--agent", "codex"]
```

### Claude Desktop, Cursor and other MCP clients

```json
{
  "mcpServers": {
    "agentmemory": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/<owner>/agentmemorymcp", "agentmemorymcp", "serve", "--agent", "me"]
    }
  }
}
```

Once the package is on PyPI, `uvx agentmemorymcp serve --agent me` replaces the `--from git+…` form.

### Claude Code without the plugin

```
claude mcp add agentmemory -- uvx --from git+https://github.com/<owner>/agentmemorymcp agentmemorymcp serve --agent me
```

## Use your existing notes

```
uvx --from git+https://github.com/<owner>/agentmemorymcp agentmemorymcp init --agent notes --vault ~/Documents/MyVault
```

This links the folder (a symlink, nothing is copied) as the wiki of agent `notes` and builds the index. If the
folder has no `wiki/` subfolder, every `.md` file in it is a page; dot-folders such as `.obsidian` are skipped.
Pages the agent writes land in your folder, so keep it under version control. Then run the server with
`--agent notes`.

## Where things live

```
~/.agentmemorymcp/
  me/                    one folder per agent (its wiki)
    CLAUDE.md            wiki rules the agent follows when adding knowledge (edit them)
    index.md  log.md     table of contents, append-only log
    wiki/**.md           pages
    raw/                 sources filed with source_add (immutable)
  .persona/user/PERSONA.md, SOUL.md       about you, read at session start (edit by hand, max 40 lines)
  .persona/agents/<agent>/SOUL.md          each agent's mission and style
  .index/                search indexes, facts, cache, proposals (rebuildable; never commit)
  .index/acl.json        who may read or propose to which wiki (optional)
  layout.json            per-agent page folder override (written by init --vault)
```

Every non-dot folder in the memory folder is treated as an agent's wiki, so keep other files out of it. Environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `AGENTMEMORY_ROOT` | `~/.agentmemorymcp` | memory folder |
| `AGENTMEMORY_AGENT` | `me` | agent name |
| `AGENTMEMORY_SOURCE_DIRS` | (none) | extra folders `source_add from_file` may read, besides `~/Downloads`, `~/Desktop`, `~/Documents` and the temp folder (separated by `:`) |
| `FASTEMBED_CACHE_PATH` | `~/.cache/agentmemorymcp/models` | where the embedding model is stored |

## Tools

| Tool | What it does |
|---|---|
| `memory_search` | passages from your wiki (or `scope="all"` / a list of agents you may read), plus cached answers |
| `memory_get` | one page or chunk |
| `memory_write`, `page_patch` | write a page, replace one exact passage |
| `index_update`, `log_append`, `wiki_check`, `wiki_list`, `wiki_rules` | keep the wiki tidy |
| `source_add`, `source_list`, `source_get` | file immutable sources in `raw/` |
| `fact_record`, `fact_current` | dated facts with history |
| `cache_lookup`, `cache_save` | the answer cache |
| `rule_add`, `rule_list` | standing rules with validity windows |
| `memory_propose`, `memory_pending`, `memory_review` | edits to another agent's wiki, reviewed by its owner |
| `persona_get`, `soul_get`, `persona_propose` | your profile and the agent's own soul file |
| `whoami` | the agent this connection acts as |

Prompt: `ingest` (step-by-step recipe for adding a document).

## Sharing between agents

```json
{"research": {"read": ["*"], "propose": ["coding"]},
 "personal": {"read": [], "propose": []}}
```

Save this as `~/.agentmemorymcp/.index/acl.json`. Wikis not listed are closed to other agents (the default).
`"*"` means every agent. Changes apply on the next call, with no restart. Pages under `wiki/private/` or with
`private: true` in their front matter stay hidden from other agents even when the wiki is readable.

**Security note.** In stdio mode (the default) the agent name comes from the client's config, so any process
that can start the server can pick any name: the ACL keeps agents from wandering into each other's notes, but
it is not a security boundary between users. For enforced identities run HTTP mode, where each agent gets its
own bearer token:

```
agentmemorymcp tokens --agents research coding       # writes ~/.agentmemorymcp/.index/tokens.json (0600)
agentmemorymcp serve --http --port 8787             # listens on 127.0.0.1 only
```

and point each client at `http://127.0.0.1:8787/mcp` with `Authorization: Bearer <its token>`.

## ChatGPT and claude.ai

Not supported in v0.1. ChatGPT custom connectors and claude.ai web connectors need a public HTTPS server
with OAuth or no authentication; they cannot start a local process. Exposing your memory folder to the internet
through a tunnel is possible with HTTP mode, but it is not covered here.

## Known limits

- A cached answer to a near-identical question that differs in one word ("from X to Y" vs "from X by Y") can
  score as the same question. The tool returns the cached question so the agent can check, and the agent
  should search again when it differs.
- English embeddings (`bge-small-en-v1.5`). Keyword search works for any language.
- Tested on macOS; CI runs the tests on Linux. Windows is untested.

## Development

```
uv run --extra test pytest -q
```

## License

MIT
