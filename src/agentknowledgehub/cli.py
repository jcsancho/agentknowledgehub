"""Command line: agentknowledgehub init | serve | tokens | index."""
from __future__ import annotations

import argparse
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

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
