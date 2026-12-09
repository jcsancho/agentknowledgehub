# Agent Knowledge Hub: shared, persistent memory for your AI agents

**A local MCP memory server for Claude Code, Codex and any MCP client.** Each of your agents gets long-term
memory that lives on your machine, and they can share it with each other when you allow it: a Markdown wiki it can read and write (or your existing Obsidian vault), semantic +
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

Website: https://agentknowledgehub.com

## Quick start (Claude Code, 2 minutes)

1. Install [uv](https://docs.astral.sh/uv/) if you don't have it:

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh        # macOS / Linux
   ```

2. In Claude Code, add the plugin:

   ```
   /plugin marketplace add jcsancho/agentknowledgehub
   /plugin install agentknowledgehub@agentknowledgehub
   ```

   Claude Code asks for a **memory folder** (press Enter for `~/.agentknowledgehub`) and an **agent name**
   (Enter for `me`).

3. Restart Claude Code. The first start installs the Python packages and downloads a ~65 MB embedding model
   (to `~/.cache/agentknowledgehub/models`), so it can take a minute or two. Run `/mcp`: `agentknowledgehub` should
   say *connected*. If it says *failed*, wait a moment and reconnect from the same menu.

4. Try it:

   > Remember that the Plover launch is on 14 March 2027.

   Then, in a new session:

   > When is the Plover launch?

That's it. Your notes are plain Markdown in `~/.agentknowledgehub/me/wiki/`; open them in any editor or in
Obsidian. The plugin also adds an `agent-knowledge` skill that tells Claude when to search, save and cache.

Requirements: macOS or Linux, Python 3.10+ (uv installs it for you), about 300 MB of disk for the packages
and model. No API key, no account, nothing leaves your machine.

## Other ways to install

All of these run the same server; pick a different `--agent` name per tool if you want each to have its own
wiki, or the same name to share one.

<details>
<summary><b>Claude Code without the plugin</b></summary>

```bash
claude mcp add agentknowledgehub -- uvx --from git+https://github.com/jcsancho/agentknowledgehub agentknowledgehub serve --agent me
```

</details>

<details>
<summary><b>Codex CLI</b></summary>

```bash
codex mcp add agentknowledgehub -- uvx --from git+https://github.com/jcsancho/agentknowledgehub agentknowledgehub serve --agent codex
```

or in `~/.codex/config.toml`:

```toml
[mcp_servers.agentknowledgehub]
command = "uvx"
args = ["--from", "git+https://github.com/jcsancho/agentknowledgehub", "agentknowledgehub", "serve", "--agent", "codex"]
```

</details>

<details>
<summary><b>Claude Desktop, Cursor, Windsurf and other MCP clients</b></summary>

Add this to the client's MCP config (Claude Desktop: *Settings → Developer → Edit Config*;
Cursor: `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "agentknowledgehub": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/jcsancho/agentknowledgehub", "agentknowledgehub", "serve", "--agent", "me"]
    }
  }
}
```

If the client can't find `uvx`, use its full path (`which uvx`).

</details>

<details>
<summary><b>From a clone (for development)</b></summary>

```bash
git clone https://github.com/jcsancho/agentknowledgehub && cd agentknowledgehub
uv run agentknowledgehub init --agent me      # optional: creates the folder and downloads the model now
uv run agentknowledgehub serve --agent me     # stdio server; point your client at this command
```

</details>

### Troubleshooting

| Symptom | Fix |
|---|---|
| `/mcp` shows *failed* on the first start | the packages and model are still downloading; wait a minute and reconnect |
| `uv: command not found` | install uv (step 1) and restart the terminal / app |
| the agent never uses its memory | ask it to "check your memory", or make sure the `agent-knowledge` skill is enabled (`/plugin`) |
| `source_add` refuses a file | it only reads `~/Downloads`, `~/Desktop`, `~/Documents` and the temp folder; add others with `AGENTKNOWLEDGE_SOURCE_DIRS` |

### Uninstall

`/plugin uninstall agentknowledgehub` (or remove the MCP entry from your client). Your notes stay in
`~/.agentknowledgehub`; delete that folder and `~/.cache/agentknowledgehub` to remove everything.

## Use your existing notes

```
uvx --from git+https://github.com/jcsancho/agentknowledgehub agentknowledgehub init --agent notes --vault ~/Documents/MyVault
```

This links the folder (a symlink, nothing is copied) as the wiki of agent `notes` and builds the index. If the
folder has no `wiki/` subfolder, every `.md` file in it is a page; dot-folders such as `.obsidian` are skipped.
Pages the agent writes land in your folder, so keep it under version control. Then run the server with
`--agent notes`.

## Where things live

```
~/.agentknowledgehub/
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
| `AGENTKNOWLEDGE_ROOT` | `~/.agentknowledgehub` | memory folder |
| `AGENTKNOWLEDGE_AGENT` | `me` | agent name |
| `AGENTKNOWLEDGE_SOURCE_DIRS` | (none) | extra folders `source_add from_file` may read, besides `~/Downloads`, `~/Desktop`, `~/Documents` and the temp folder (separated by `:`) |
| `FASTEMBED_CACHE_PATH` | `~/.cache/agentknowledgehub/models` | where the embedding model is stored |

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

Save this as `~/.agentknowledgehub/.index/acl.json`. Wikis not listed are closed to other agents (the default).
`"*"` means every agent. Changes apply on the next call, with no restart. Pages under `wiki/private/` or with
`private: true` in their front matter stay hidden from other agents even when the wiki is readable.

**Security note.** In stdio mode (the default) the agent name comes from the client's config, so any process
that can start the server can pick any name: the ACL keeps agents from wandering into each other's notes, but
it is not a security boundary between users. For enforced identities run HTTP mode, where each agent gets its
own bearer token:

```
agentknowledgehub tokens --agents research coding       # writes ~/.agentknowledgehub/.index/tokens.json (0600)
agentknowledgehub serve --http --port 8787             # listens on 127.0.0.1 only
```

and point each client at `http://127.0.0.1:8787/mcp` with `Authorization: Bearer <its token>`.

## Sharing a wiki with other people

`export` copies one agent's wiki into a plain folder you can keep in a private git repo. `import` adds such a
folder, or the repo's URL, to someone else's memory as a wiki of its own, next to theirs.

```
# you: export the wiki "research" and push it to a private GitHub repo
agentknowledgehub export --agent research --out ~/research-wiki
cd ~/research-wiki && git init && git add -A && git commit -m "research wiki"
gh repo create research-wiki --private --source . --push
gh api -X PUT repos/<you>/research-wiki/collaborators/<friend> -f permission=pull   # invite a friend, read-only

# your friend: add it as the wiki "alice-research" and let their agent read it
agentknowledgehub import https://github.com/<you>/research-wiki --agent alice-research
#   then in ~/.agentknowledgehub/.index/acl.json: {"alice-research": {"read": ["me"]}}
#   and search with memory_search scope="all" (or scope="alice-research")
```

- **What goes out:** pages, `index.md`, `log.md`, the wiki rules (`CLAUDE.md`) and `raw/` sources. Private pages
  (`wiki/private/`, `private: true`) and superseded rule pages are left out, and so are `index.md` / `log.md`
  lines that link to them. `raw/` files have no private flag: check them before you push.
- **What stays home:** search indexes, the answer cache, proposals, tokens, `acl.json` and `.persona/`.
- **Updates:** run `export` again into the same folder (it is refreshed in place and its `.git` is kept), commit
  and push. Your friend runs the same `import` with `--replace`.
- **Safe by default:** `import` never overwrites a wiki it did not create, and `export` only writes to an empty
  folder or one holding an earlier export.
- **Backup of your own memory:** `export --all` also keeps private pages, superseded rules and dated facts
  (`facts.jsonl`). Keep such a repo private. On a new machine, `import` it under the same agent name.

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
