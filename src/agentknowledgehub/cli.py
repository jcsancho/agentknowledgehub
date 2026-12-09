"""Command line: agentknowledgehub init | serve | tokens | export | import."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .init import DEFAULT_ROOT, ensure_root, link_vault

DEFAULT_AGENT = os.environ.get("AGENTKNOWLEDGE_AGENT") or "me"


def _init(a):
    from .server import check_agent
    root = Path(a.root).expanduser()
    check_agent(a.agent)
    v = link_vault(root, a.agent, Path(a.vault)) if a.vault else ensure_root(root, a.agent)
    print(f"wiki for agent '{a.agent}': {v}" + (f" -> {Path(a.vault).expanduser()}" if a.vault else ""))
    print(f"profile files to edit: {root / '.persona'}")
    if not a.no_index:
        from .fleet import FleetMemory
        print("building the search index (first run downloads a ~65 MB embedding model)...", flush=True)
        r = FleetMemory(root, a.agent).index(a.agent).build(background=False)
        print(f"indexed: {r}")


def _serve(a):
    from .server import serve_http, serve_stdio
    if a.http:
        serve_http(Path(a.root), a.port)
    else:
        serve_stdio(Path(a.root), a.agent)


def _tokens(a):
    from .server import make_tokens
    t = make_tokens(Path(a.root).expanduser(), a.agents)
    print(f"wrote {len(t)} tokens to {Path(a.root).expanduser() / '.index' / 'tokens.json'} (mode 0600); "
          "copy each into that agent's MCP config, never into a repo")


def _export(a):
    from .share import export_wiki
    r = export_wiki(Path(a.root), a.agent, Path(a.out), full=a.all)
    print(f"exported wiki '{a.agent}' to {r['out']}: {r['pages']} pages, {r['sources']} sources"
          + (f", {r['facts']} facts (private pages included)" if a.all else
             f"; left out {r['left_out']} private or superseded pages"))
    if not a.all:
        print("check raw/ before sharing: filed sources have no private flag and are all included")


def _import(a):
    from .share import import_wiki
    root = Path(a.root).expanduser()
    r = import_wiki(root, a.agent, a.source, replace=a.replace)
    print(f"imported '{r['from']}' (exported {r['exported']}) as wiki '{r['agent']}': {r['wiki']}; "
          f"{r['pages']} pages, {r['sources']} sources, {r['facts']} facts")
    if r["warning"]:
        print("warning: " + r["warning"])
    print(f"other agents can't read it yet: add {json.dumps({r['agent']: {'read': ['<your agent>']}})} to "
          f"{root / '.index' / 'acl.json'}, then search it with memory_search scope=\"all\" or "
          f"scope=\"{r['agent']}\"")
    if not a.no_index:
        from .fleet import FleetMemory
        print("building the search index (first run downloads a ~65 MB embedding model)...", flush=True)
        print(f"indexed: {FleetMemory(root, a.agent).index(a.agent).build(background=False)}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agentknowledgehub", description="Local MCP memory server for AI agents.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__import__('agentknowledgehub').__version__}")
    sub = p.add_subparsers(required=True, dest="cmd")

    s = sub.add_parser("init", help="create the memory root and an agent's wiki (or link an existing folder)")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", default=DEFAULT_AGENT)
    s.add_argument("--vault", help="existing Markdown/Obsidian folder to use as this agent's wiki (symlinked)")
    s.add_argument("--no-index", action="store_true", help="skip building the index (and the model download)")
    s.set_defaults(fn=_init)

    s = sub.add_parser("serve", help="run the MCP server (stdio by default)")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", default=DEFAULT_AGENT, help="stdio mode: the agent this process acts as")
    s.add_argument("--http", action="store_true", help="multi-agent HTTP mode on 127.0.0.1 with bearer tokens")
    s.add_argument("--port", type=int, default=8787)
    s.set_defaults(fn=_serve)

    s = sub.add_parser("tokens", help="HTTP mode: write one bearer token per agent")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agents", nargs="+", required=True)
    s.set_defaults(fn=_tokens)

    s = sub.add_parser("export", help="copy an agent's wiki to a folder you can commit to a (private) git repo")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", default=DEFAULT_AGENT)
    s.add_argument("--out", required=True, help="empty folder, or one holding an earlier export (it is refreshed)")
    s.add_argument("--all", action="store_true",
                   help="backup of your own memory: also private pages, superseded rules and dated facts")
    s.set_defaults(fn=_export)

    s = sub.add_parser("import", help="add an exported wiki (folder or git URL) to this memory as its own wiki")
    s.add_argument("source", help="export folder, or git URL such as https://github.com/alice/research-wiki")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", required=True, help="name for the imported wiki, e.g. alice")
    s.add_argument("--replace", action="store_true", help="update a wiki imported earlier under this name")
    s.add_argument("--no-index", action="store_true", help="skip building the index (and the model download)")
    s.set_defaults(fn=_import)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
