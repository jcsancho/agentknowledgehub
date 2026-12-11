"""Command line: agentknowledgehub install | init | serve | tokens | list | delete | export | import | backup | share | sync."""
from __future__ import annotations

import argparse
import json
import os
import re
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
    from .share import import_all, import_wiki
    root = Path(a.root).expanduser()
    if a.agent:
        r = import_wiki(root, a.agent, a.source, replace=a.replace)
        print(f"imported '{r['from']}' (exported {r['exported']}) as wiki '{r['agent']}': {r['wiki']}; "
              f"{r['pages']} pages, {r['sources']} sources, {r['facts']} facts")
        if r["warning"]:
            print("warning: " + r["warning"])
        print(f"other agents can't read it yet: add {json.dumps({r['agent']: {'read': ['<your agent>']}})} to "
              f"{root / '.index' / 'acl.json'}, then search it with memory_search scope=\"all\" or "
              f"scope=\"{r['agent']}\"")
        agents = [a.agent]
    else:
        r = import_all(root, a.source, replace=a.replace)
        agents = r["agents"]
        print(f"restored {len(agents)} wikis from the backup of {r['exported']}: {', '.join(agents)}; "
              f"{r['pages']} pages, {r['facts']} facts")
        for w in r["warnings"]:
            print("warning: " + w)
        for f in r["kept"]:
            print(f"kept this machine's {f} (the backup has a different one)")
        print("HTTP mode tokens are never backed up: make new ones with agentknowledgehub tokens --agents ...")
    if not a.no_index:
        from .fleet import FleetMemory
        print("building the search index (first run downloads a ~65 MB embedding model)...", flush=True)
        for ag in agents:
            print(f"indexed {ag}: {FleetMemory(root, ag).index(ag).build(background=False)}")


def _list(a):
    from .share import wiki_list
    rows = wiki_list(Path(a.root))
    if not rows:
        print(f"no wikis in {Path(a.root).expanduser()}; create one with: agentknowledgehub init --agent <name>")
    for r in rows:
        extra = "".join(f"\n    {k}: {r[k]}" for k in ("backup", "share") if r[k])
        print(f"{r['name']}: {r['pages']} pages, {r['kind']}{extra}")


def _delete(a):
    from .share import wiki_delete
    r = wiki_delete(Path(a.root), a.agent, yes=a.yes)
    print(f"removed the link to wiki '{r['agent']}' (its folder is untouched)" if r["linked"]
          else f"moved wiki '{r['agent']}' to {r['trash']} (delete that folder to free the space)")
    for f in r["still_named_in"]:
        print(f"note: {f} still names '{r['agent']}'; edit it so a new wiki of that name gets no old access")


def _published(r, what):
    print(f"{what} of wiki '{r['agent']}': {r['pages']} pages" + (f", {r['facts']} facts" if r["facts"] else "")
          + f" -> {r['remote']}" + ("" if r["committed"] else " (no changes since last time)"))
    print(f"local copy: {r['folder']}")


def _backup(a):
    from .share import backup
    r = backup(Path(a.root), a.agent, a.repo)
    if a.agent:
        _published(r, "backup")
        print(f"restore on a new machine: agentknowledgehub import {r['remote']} --agent {r['agent']}")
        return
    print(f"backup of {len(r['agents'])} wikis ({', '.join(r['agents'])}): {r['pages']} pages, {r['facts']} facts, "
          f"profile and acl.json -> {r['remote']}" + ("" if r["committed"] else " (no changes since last time)"))
    print(f"local copy: {r['folder']}")
    print(f"restore on a new machine: agentknowledgehub import {r['remote']}")


def _share(a):
    from .share import share
    r = share(Path(a.root), a.agent, a.repo, a.users)
    _published(r, "share")
    print(f"left out {r['left_out']} private or superseded pages; check raw/ sources in {r['folder']}")
    if r.get("invited"):
        print(f"invited (read-only): {', '.join(r['invited'])}; they accept the invite on GitHub")
    print(f"they add it with: agentknowledgehub import {r['remote']} --agent <name>")


def _sync(a):
    from . import sync
    root = Path(a.root).expanduser()
    if a.run:
        r = sync.run(root)
        print(json.dumps(r, indent=1))
        return
    if a.off:
        removed = sync.remove_timer()
        sync.save_settings(root, {})
        print("sync stopped" if removed else "no timer was set; sync settings cleared")
        return
    pull_only = [f for f, v in (("--prefix", a.prefix), ("--readable-by", a.readable_by), ("--no-index", a.no_index)) if v]
    push_only = [f for f, v in (("--with", a.users), ("--backup-repo", a.backup_repo), ("--share-repo", a.share_repo)) if v]
    if a.source and push_only:
        raise SystemExit(f"{', '.join(push_only)} is for sharing your own wikis; leave it out with --from")
    if not a.source and pull_only:
        raise SystemExit(f"{', '.join(pull_only)} is for pulling someone's wikis: add --from <their shared repo URL>")
    if not a.every and (a.source or pull_only or push_only or a.no_timer):
        raise SystemExit("add --every (e.g. --every 15m) to start sync; see sync --status for the current settings")
    if a.status or not a.every:
        s, st = sync.load_settings(root), sync.load_state(root)
        if not s:
            print("sync is off. Start it with: agentknowledgehub sync --every 15m (your wikis to GitHub), or "
                  "agentknowledgehub sync --from <shared repo URL> --prefix <name>- --every 15m (someone else's)")
            return
        print(f"every {s.get('every')}; push: {'on' if s.get('push') else 'off'}; "
              f"pull: {s['pull']['from'] + ' as ' + s['pull'].get('prefix', '') + '<wiki>' if s.get('pull') else 'off'}")
        print(f"timer: {sync.plist_path() if sync.plist_path().exists() else 'not installed'}")
        last = st.get("last_run") or {}
        print(f"last run: {last.get('time', 'never')}; last good run: {st.get('last_ok', 'never')}")
        for e in last.get("errors", []):
            print("error: " + e)
        return
    seconds = sync.parse_every(a.every)
    s = sync.load_settings(root)
    s["every"] = a.every
    if a.source:
        if not a.prefix or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*[-_]", a.prefix):
            raise SystemExit("give --prefix ending in - or _ (e.g. jose-): the copies are named <prefix><wiki>, so "
                             "they never take the name of a wiki of your own")
        s["pull"] = {"from": a.source, "prefix": a.prefix, "readable_by": a.readable_by or ["*"]}
    else:
        from .share import _check_users
        _check_users(a.users)
        s["push"] = {k: v for k, v in (("backup_repo", a.backup_repo), ("share_repo", a.share_repo)) if v} or True
    sync.save_settings(root, s)
    if a.users and not a.source:              # invite once, with the first push
        from .share import share_all
        r = share_all(root, repo=a.share_repo, users=a.users)
        print(f"shared {len(r['agents'])} wikis without private pages -> {r['remote']}; invited (read-only): "
              f"{', '.join(r['invited'])}; they accept the invite on GitHub")
    print("first sync now...", flush=True)
    r = sync.run(root, index=not a.no_index)
    for job in ("backup", "share"):
        if job in r:
            print(f"{job}: {r[job]['remote']}" + ("" if r[job]["committed"] else " (no changes)"))
    if "pull" in r:
        p = r["pull"]
        print(f"pulled: {len(p['created'])} new, {len(p['updated'])} updated")
        for x in p["skipped"]:
            print("skipped " + x)
        for x in p["failed"]:
            print("failed " + x)
        for x in p["gone_upstream"]:
            print(f"{x}: no longer shared upstream; kept here (delete it with: agentknowledgehub delete --agent {x} --yes)")
    if r.get("errors"):
        for e in r["errors"]:
            print("error: " + e)
        raise SystemExit("the first sync failed, so no timer was set; fix the error and run the same command again")
    if a.no_timer:
        print("no timer set (--no-timer)")
        return
    print(f"timer set: every {a.every} ({sync.install_timer(root, seconds)}); log: {root / '.index' / 'sync.log'}")
    if a.source:
        print(f"the copies are read-only; your agents read them with memory_search scope=\"all\"")


def _install(a):
    from .install import apply, plan
    root = Path(a.root).expanduser()
    agents_dir = a.agents_dir
    if not agents_dir:
        if not sys.stdin.isatty():
            raise SystemExit("give the folder that holds your agents with --agents-dir")
        agents_dir = input("Where do your agents live? [~/agents] ").strip() or "~/agents"
    split = lambda v: [x.strip() for x in v.split(",") if x.strip()] if v else None
    rows = plan(root, Path(agents_dir), split(a.only), split(a.skip), a.create_missing)
    if not rows:
        raise SystemExit(f"no agent folders (a folder with a CLAUDE.md or AGENTS.md) in {agents_dir}")
    say = {"move": "move wiki to the memory folder, link it back, wire up", "create": "create a wiki, wire up",
           "done": "wiki already moved; check the wiring"}
    for r in rows:
        print(f"  {r['agent']:<28} {say.get(r['action']) or 'skip: ' + r['why']}")
    todo = [r for r in rows if r["action"] != "skip"]
    if not todo or a.dry_run:
        print("nothing to do" if not todo else "dry run: nothing changed")
        return
    print(f"memory folder: {root}")
    if not a.yes:
        if not sys.stdin.isatty():
            raise SystemExit("run again with --yes to do it")
        if input(f"Go ahead with {len(todo)} agents? [y/N] ").strip().lower() not in ("y", "yes"):
            raise SystemExit("nothing changed")
    for r in apply(root, todo):
        print(f"  {r['agent']:<28} " + ("; ".join(r["changes"]) or "nothing to change"))
    failed = [r["agent"] for r in todo if r["changes"][:1] and r["changes"][0].startswith("FAILED")]
    if failed:
        raise SystemExit(f"{len(failed)} of {len(todo)} agents failed ({', '.join(failed)}); fix what the lines above "
                         "say and run install again: it picks up where it stopped")
    print("done. Restart each agent; `/mcp` should show agentknowledgehub connected. The first start builds the "
          "search index in the background (big wikis take minutes; keyword search works meanwhile). If it says "
          "'Pending approval', Claude Code doesn't trust that folder yet: start `claude` there once and accept.")
    if any(r["action"] == "move" for r in todo):
        print("the moved wikis now show as deleted plus a link in each agent's git repo; commit that if you keep the "
              "agents in git. Their off-machine copy is now `agentknowledgehub backup`.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="agentknowledgehub", description="Local MCP memory server for AI agents.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__import__('agentknowledgehub').__version__}")
    sub = p.add_subparsers(required=True, dest="cmd")

    s = sub.add_parser("install", help="move your agents' wikis into the memory folder and connect each agent")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agents-dir", help="folder with one folder per agent (asked if left out), e.g. ~/agents")
    s.add_argument("--only", help="comma-separated agent names to include")
    s.add_argument("--skip", help="comma-separated agent names to leave alone")
    s.add_argument("--create-missing", action="store_true", help="give agents without a wiki a new one")
    s.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    s.add_argument("--yes", action="store_true", help="don't ask before changing anything")
    s.set_defaults(fn=_install)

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

    s = sub.add_parser("import", help="add an exported wiki, or restore a whole backup (folder or git URL)")
    s.add_argument("source", help="export or backup folder, or git URL such as https://github.com/alice/research-wiki")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", help="name for one imported wiki, e.g. alice; leave out to restore a whole-memory backup")
    s.add_argument("--replace", action="store_true", help="update wikis imported or restored earlier")
    s.add_argument("--no-index", action="store_true", help="skip building the index (and the model download)")
    s.set_defaults(fn=_import)

    s = sub.add_parser("list", help="list the wikis in the memory folder")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.set_defaults(fn=_list)

    s = sub.add_parser("delete", help="remove a wiki (moved to <root>/.trash; a linked folder only loses its link)")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", required=True)
    s.add_argument("--yes", action="store_true", help="really do it")
    s.set_defaults(fn=_delete)

    s = sub.add_parser("backup", help="push a full copy of every wiki (or one) to a private GitHub repo")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", help="back up only this wiki (default: all wikis, their facts, profile and acl.json)")
    s.add_argument("--repo", help="GitHub repo name (default knowledge-backup, or <agent>-knowledge-backup with "
                                  "--agent; created private) or a git URL")
    s.set_defaults(fn=_backup)

    s = sub.add_parser("share", help="push a wiki without its private pages to a private GitHub repo and invite people")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", default=DEFAULT_AGENT)
    s.add_argument("--repo", help="GitHub repo name (default <agent>-knowledge, created private) or a git URL")
    s.add_argument("--with", dest="users", nargs="+", default=[], metavar="USER",
                   help="GitHub users to invite with read-only access")
    s.set_defaults(fn=_share)

    s = sub.add_parser("sync", help="on a timer: back up and share your wikis to GitHub, or pull someone's shared wikis")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--every", help="how often: 15m, 1h, 2h, 1d (5m at least); sets up the timer")
    s.add_argument("--from", dest="source", help="pull mode: git URL of someone's shared repo (made by their sync)")
    s.add_argument("--prefix", help="pull mode: name the copies <prefix><wiki>, e.g. jose-")
    s.add_argument("--readable-by", nargs="+", metavar="AGENT",
                   help="pull mode: agents allowed to read the new copies (default: all, '*')")
    s.add_argument("--with", dest="users", nargs="+", default=[], metavar="USER",
                   help="push mode: GitHub users to invite read-only to the shared repo")
    s.add_argument("--backup-repo", help="push mode: repo for the full backup (default knowledge-backup)")
    s.add_argument("--share-repo", help="push mode: repo for the shared wikis (default knowledge-share)")
    s.add_argument("--status", action="store_true", help="show the settings and the last run")
    s.add_argument("--off", action="store_true", help="stop the timer and clear the settings")
    s.add_argument("--run", action="store_true", help="one sync now with the saved settings (what the timer runs)")
    s.add_argument("--no-timer", action="store_true", help="save the settings and sync once, but set no timer")
    s.add_argument("--no-index", action="store_true", help="pull mode: skip building the search index")
    s.set_defaults(fn=_sync)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
