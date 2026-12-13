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
  source, quote and support count. `memory_search` returns the facts close to a question, and `fact_list` lists them.
- **Answer cache.** Earlier answers to questions close in meaning come back with their source pages, and are
  dropped automatically when a source page changes. Only questions that come back are cached: a search says
  `asked_before: true` when the agent asked something this close between 30 minutes and 30 days ago
  (searching again inside one task doesn't count), so one-off questions cost no extra `cache_save` call. The log behind this keeps only each question's embedding, never its text.
- **Tables.** For many items with the same fields (proteins with target and trial phase, leads, papers), an
  agent keeps rows in a table and asks `table_query("proteins", where={"phase": {">=": 2}}, sort="phase")`.
  An optional key column (`name`) turns a repeat row into an update. Tables are per agent and go into backups.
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
| `/mcp` or `claude mcp list` says *Pending approval* after `install` | Claude Code doesn't trust that folder yet, so it ignores `.claude/settings.local.json`: start `claude` there once and accept the trust prompt. Agents started with `--dangerously-skip-permissions` get the tools anyway |
| the agent never uses its memory | ask it to "check your memory", or make sure the `agent-knowledge` skill is enabled (`/plugin`) |
| `source_add` refuses a file | it only reads `~/Downloads`, `~/Desktop`, `~/Documents` and the temp folder; add others with `AGENTKNOWLEDGE_SOURCE_DIRS` |

### Uninstall

`/plugin uninstall agentknowledgehub` (or remove the MCP entry from your client). Your notes stay in
`~/.agentknowledgehub`; delete that folder and `~/.cache/agentknowledgehub` to remove everything.

## Connect a folder of agents at once

If each of your Claude Code agents has its own folder (for example `~/agents/<name>/`, with a `CLAUDE.md`
and a wiki folder named `<name>-wiki`), one command moves every wiki into the memory folder and connects
every agent:

```bash
uvx --from git+https://github.com/jcsancho/agentknowledgehub agentknowledgehub install
```

It asks where your agents live, shows one line per agent, and asks before changing anything. For each agent
it:

- moves `<name>-wiki` to `~/.agentknowledgehub/<name>` and leaves a link at the old path, so paths in the
  agent's instructions and scripts keep working;
- adds the `agentknowledgehub` server (`--agent <name>`) to the agent's `.mcp.json`, keeping other servers;
- approves the server and allows its tools in the agent's `.claude/settings.local.json`, so it starts
  without a prompt;
- adds a short "Memory: Agent Knowledge Hub" section to the agent's `CLAUDE.md` (once).

Last, if the GitHub CLI is logged in (`gh auth login`), it sets up two private repos and a timer (see
*Managing, backing up and sharing wikis*): `knowledge-backup` (everything) and `knowledge-share` (your wikis without private
pages), updated every 15 minutes (`--every 1h`, `2h`, `1d` ...; `--no-github` skips it). The plan it shows says so first.

Then restart each agent. The first start builds the search index in the background; keyword search works
meanwhile. Options: `--agents-dir DIR`, `--dry-run`, `--yes`, `--only a,b`, `--skip a,b`, and
`--create-missing` to give agents without a wiki a new one. Running it again changes nothing that is done.
It skips, with the reason, folders it can't handle safely: an `.mcp.json` or settings file it can't read, a
wiki with relative links to files outside it, or a Codex-only folder (`AGENTS.md`; connect those as shown in
*Other ways to install*), or an `agentknowledgehub` entry in `.mcp.json` that serves another agent or
folder. An entry that already serves the same agent is kept as it is.
It never runs git: if your agents are in git, each moved wiki shows as deleted plus a link until you
commit, and `agentknowledgehub backup` is the wikis' copy off the machine.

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
| `memory_search` | passages from your wiki (or `scope="all"` / a list of agents you may read), plus matching facts, your matching tables and cached answers; a very close cached answer comes alone, a very close fact with short page rows |
| `memory_get` | one page or chunk |
| `memory_write`, `page_patch` | write a page, replace one exact passage |
| `index_update`, `log_append`, `wiki_check`, `wiki_list`, `wiki_rules` | keep the wiki tidy |
| `source_add`, `source_list`, `source_get` | file immutable sources in `raw/` |
| `fact_record`, `fact_current`, `fact_list` | dated facts with history; list the keys you have |
| `cache_lookup`, `cache_save` | the answer cache |
| `table_add`, `table_query`, `table_list`, `table_remove` | tables of rows you filter and sort (a catalogue) |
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
`read` also lets an agent see that wiki's current facts in a `scope="all"` search, including facts taken from
private pages. Tables are never shared.

**Security note.** In stdio mode (the default) the agent name comes from the client's config, so any process
that can start the server can pick any name: the ACL keeps agents from wandering into each other's notes, but
it is not a security boundary between users. For enforced identities run HTTP mode, where each agent gets its
own bearer token:

```
agentknowledgehub tokens --agents research coding       # writes ~/.agentknowledgehub/.index/tokens.json (0600)
agentknowledgehub serve --http --port 8787             # listens on 127.0.0.1 only
```

and point each client at `http://127.0.0.1:8787/mcp` with `Authorization: Bearer <its token>`.

## Managing, backing up and sharing wikis

```
agentknowledgehub list                                   # every wiki: pages, own / linked / imported, its repos
agentknowledgehub delete --agent old --yes               # moves it to ~/.agentknowledgehub/.trash
agentknowledgehub backup                                 # everything, to one private GitHub repo
agentknowledgehub import <backup URL>                    # restore everything on a new machine
agentknowledgehub share --with bob                      # all your wikis without private pages, bob invited
agentknowledgehub sync alice                             # get what alice shared with you, as alice-<wiki>, kept up to date
agentknowledgehub sync --every 1h                        # back up and share your own wikis every hour
agentknowledgehub share --agent research --with bob      # one wiki in its own repo
agentknowledgehub import <folder or git URL> --agent alice-research
```

`backup` and `share` need the GitHub CLI (`gh auth login` once), or `--repo <git URL>` of a repo you made yourself.
They keep a local copy in `~/agentknowledgehub-repos/` and push it.

**Back up in case your machine fails.** All agents share one memory folder, so `backup` saves all of it to one
private repo, `knowledge-backup` (created the first time; it refuses a repo that is not private): every wiki with
its private pages, superseded rules, dated facts, tables and `SOUL.md`, every other file in it (images, JSON, drawings),
your `.persona/user/` profile and `acl.json`.
Linked folders are copied too. Run it again whenever you like; it commits only what changed, and wikis you
deleted leave the backup. On a new machine:

```
agentknowledgehub import https://github.com/<you>/knowledge-backup
```

It restores every wiki and rebuilds the search indexes. An empty wiki, like the one a fresh install creates, is
filled in; if a wiki of the same name already has pages, it stops before changing anything, and keeps this machine's own profile or `acl.json` if they differ from the backup. HTTP-mode
tokens are never backed up: make new ones with `agentknowledgehub tokens`. `backup --agent X` saves one wiki to
`X-knowledge-backup`; restore it with `import <URL> --agent X`.

**Share one wiki.** `share --agent X` pushes that wiki to its own private repo, `<agent>-knowledge`, and `--with`
invites GitHub users. Your friend adds it next to their own wikis:

```
agentknowledgehub import https://github.com/<you>/research-knowledge --agent alice-research
#   then in ~/.agentknowledgehub/.index/acl.json: {"alice-research": {"read": ["me"]}}
#   and search with memory_search scope="all" (or scope="alice-research")
```

To update, run `share` again; your friend runs the same `import` with `--replace`.

**Share everything with someone, kept up to date (macOS).** Three short commands:

```
agentknowledgehub sync --every 15m        # you, once (install does this): backup + share every 15 minutes
agentknowledgehub share --with bob        # you: invite bob (GitHub name) to your knowledge-share repo
agentknowledgehub sync <your GitHub name> # bob, after accepting the invite on github.com
```

GitHub gives read-only access only on an organization's repo: on a personal account an invited person can also
push (sync only reads), and `share` says so. For read-only, use `--repo <org>/knowledge-share`.

On your machine each run backs up the whole memory to `knowledge-backup` and pushes all your own wikis, without
private pages, to one private repo, `knowledge-share`. Wikis you got from someone else are never passed on. On
bob's machine each run fetches your `knowledge-share` (over SSH, or HTTPS through `gh auth setup-git`) and updates
only the wikis that changed, as read-only copies named `<you>-<wiki>` (`--prefix` picks another name; a git URL
works too). His agents can read the new copies (`--readable-by`, default all agents, added to `acl.json` only for
names it has no entry for). It never touches a wiki it did not create and never deletes one: a wiki you stop
sharing is reported and kept. One timer (a launchd job) runs everything, at the interval of the last `--every`
(on a machine that already syncs, `sync --every 2h` only changes the interval; `share` adds sharing your own wikis to it, without the backup).
Off macOS, sync runs once and prints the cron line to add;
`sync --status` shows the last run, `sync --off` stops it, the output goes to `~/.agentknowledgehub/.index/sync.log`
and the settings live in `.index/sync.json`.

- **What a share leaves out:** private pages (`wiki/private/`, `private: true`), superseded rule pages, and
  `index.md` / `log.md` lines that link to them. `raw/` files have no private flag: check them before sharing.
- **What never leaves the machine:** search indexes, the answer cache, proposals and tokens; a share also leaves
  out `acl.json` and your profile. A share copies only Markdown pages and `raw/`, not images or other
  attachments; a backup copies every file.
- **Safe by default:** `import` never overwrites a wiki it did not create. `delete` asks for `--yes`, moves the
  folder to `.trash` (a linked folder only loses its link; its files are untouched) and tells you if `acl.json` or
  `tokens.json` still name the wiki. A backup folder and a share folder are never mixed.
- **Without GitHub:** `export --agent X --out DIR [--all]` writes the same folder for any git host or a USB disk;
  `import DIR --agent X` reads it back.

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
