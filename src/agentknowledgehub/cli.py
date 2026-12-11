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
    from .share import share, share_all
    if not a.agent:
        from . import sync
        r = share_all(Path(a.root), a.repo, a.users)
        s = sync.load_settings(Path(a.root))
        if s:                                       # a timer runs already: keep this share updated too (no backup
            p = s.get("push") if isinstance(s.get("push"), dict) else ({} if s.get("push") else {"backup": False})
            if a.repo:                              # is added: that one is install's or sync --every's choice)
                p["share_repo"] = a.repo
            s["push"] = p or True
            sync.save_settings(Path(a.root), s)
        print(f"shared {len(r['agents'])} wikis without private pages -> {r['remote']}"
              + ("" if r["committed"] else " (no changes since last time)"))
        print(f"left out {r['left_out']} private or superseded pages; raw/ files are all included")
        if r.get("invited"):
            print(f"invited{'' if r.get('can_write') else ' (read-only)'}: {', '.join(r['invited'])}; they accept the "
                  f"invite on github.com, then run: agentknowledgehub sync <your GitHub name>")
            if r.get("can_write"):
                print("note: GitHub gives no read-only access on a personal account's repo, so they can also push "
                      "to it (sync only reads); for read-only, keep the repo in an organization (--repo org/name)")
        print("it updates on its own while sync runs (agentknowledgehub sync --status)" if s else
              "start keeping it updated with: agentknowledgehub sync --every 15m")
        return
    r = share(Path(a.root), a.agent, a.repo, a.users)
    _published(r, "share")
    print(f"left out {r['left_out']} private or superseded pages; check raw/ sources in {r['folder']}")
    if r.get("invited"):
        print(f"invited{'' if r.get('can_write') else ' (read-only)'}: {', '.join(r['invited'])}; they accept the "
              "invite on GitHub" + ("; they can also push (a personal account's repo has no read-only access)"
                                    if r.get("can_write") else ""))
    print(f"they add it with: agentknowledgehub import {r['remote']} --agent <name>")


def _print_sync(r):
    for job in ("backup", "share"):
        if job in r:
            print(f"{job}: {r[job]['remote']}" + ("" if r[job]["committed"] else " (no changes)"))
    for prefix, p in (r.get("pulls") or {}).items():
        print(f"pulled {prefix}<wiki>: {len(p['created'])} new, {len(p['updated'])} updated")
        for x in p["skipped"]:
            print("  skipped " + x)
        for x in p["gone_upstream"]:
            print(f"  {x}: no longer shared; kept here (remove it with: agentknowledgehub delete --agent {x} --yes)")


def _print_timer(r, root):
    if r.get("timer"):
        print(f"timer set: every {r['every']} ({r['timer']}); log: {root / '.index' / 'sync.log'}")
    elif r.get("cron"):
        print(f"synced once. No timer on this system: add a cron line that runs every {r['every']}: {r['cron']}")
    else:
        print("no timer set (--no-timer)")


def _sync(a):
    from . import sync
    root = Path(a.root).expanduser()
    if a.run:
        print(json.dumps(sync.run(root), indent=1))
        return
    if a.off:
        removed = sync.remove_timer()
        sync.save_settings(root, {})
        print("sync stopped" if removed else "no timer was set; sync settings cleared")
        return
    if (a.prefix or a.readable_by) and not a.who:
        raise SystemExit("--prefix and --readable-by go with a GitHub name: agentknowledgehub sync <name>")
    if a.status or not (a.who or a.every):
        s, st = sync.load_settings(root), sync.load_state(root)
        if not s:
            print("sync is off. Get someone's shared wikis with: agentknowledgehub sync <their GitHub name>; "
                  "back up and share your own with: agentknowledgehub sync --every 15m")
            return
        p = s.get("push")
        backup = bool(p) and (not isinstance(p, dict) or p.get("backup", True))
        print(f"every {s.get('every')}; your backup: {'on' if backup else 'off'}; sharing your wikis: "
              f"{'on' if p else 'off'}")
        for prefix, p in sync.pulls(s).items():
            print(f"pulling {p['from']} as {prefix}<wiki>")
        print(f"timer: {sync.plist_path() if sync.plist_path().exists() else 'not set'}")
        last = st.get("last_run") or {}
        print(f"last run: {last.get('time', 'never')}; last good run: {st.get('last_ok', 'never')}")
        for e in last.get("errors", []):
            print("error: " + e)
        return
    pull_from = None
    if a.who:
        src, prefix = sync.resolve(a.who)
        prefix = a.prefix or prefix
        if not prefix or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*[-_]", prefix):
            raise SystemExit("give --prefix ending in - or _ (e.g. jose-): the copies are named <prefix><wiki>, so "
                             "they never take the name of a wiki of your own")
        pull_from = (src, prefix)
        print(f"getting {src} as {prefix}<wiki> (first time: a few minutes)...", flush=True)
    else:
        print("backing up and sharing your wikis...", flush=True)
    s = sync.load_settings(root)
    push = not a.who and not s.get("push") and not sync.pulls(s)     # a bare --every on a new machine: your own
    if not a.who and not push:
        print(f"changing the interval to {a.every}" + ("" if s.get("push") else
              " (your own wikis are not shared: agentknowledgehub share turns that on)"))
    r = sync.setup(root, a.every, push=push, pull_from=pull_from, readers=a.readable_by,
                   index=not a.no_index, timer=not a.no_timer)
    _print_sync(r)
    for w in r.get("warnings", []):
        print("warning (the timer tries again): " + w)
    _print_timer(r, root)
    if a.who:
        print("the copies are read-only; restart your agents, then they search them with memory_search scope=\"all\"")


def _install(a):
    from .install import apply, plan
    root = Path(a.root).expanduser()
    if a.every:
        from .sync import parse_every
        parse_every(a.every)                        # a bad interval stops before anything moves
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
    if todo and not a.no_github:
        from .sync import load_settings
        every = a.every or load_settings(root).get("every") or "15m"
        print(f"  then: back up and share to GitHub every {every}: private repos "
              "knowledge-backup (everything, private pages too) and knowledge-share (your wikis without private "
              "pages), if `gh` is logged in; --no-github skips this")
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
              "agents in git." + (" Their off-machine copy is `agentknowledgehub backup`." if a.no_github else ""))
    if not a.no_github:
        _github(root, a.every)


def _github(root: Path, every: str | None):
    """install's last step: the two private repos (knowledge-backup, knowledge-share) and the timer."""
    from . import sync
    from .share import _gh
    every = every or sync.load_settings(root).get("every") or "15m"
    try:
        if _gh("auth", "status").returncode:
            raise SystemExit("`gh` is not logged in (run `gh auth login`)")
        print(f"setting up GitHub: private repos knowledge-backup (everything) and knowledge-share (your wikis "
              f"without private pages), updated every {every}...", flush=True)
        r = sync.setup(root, every, push=True)
    except SystemExit as e:
        print(f"GitHub backup not set up: {e}\nthen run: agentknowledgehub sync --every {every}")
        return
    _print_sync(r)
    _print_timer(r, root)
    print("Their off-machine copy is now the GitHub backup. Share with someone: agentknowledgehub share --with "
          "<their GitHub name>")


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
    s.add_argument("--every", help="how often to back up and share to GitHub (default: the interval set before, "
                                   "else 15m)")
    s.add_argument("--no-github", action="store_true", help="don't set up the GitHub backup and share")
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

    s = sub.add_parser("share", help="push all your wikis (or one) without private pages to a private GitHub repo "
                                     "and invite people")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--agent", help="share only this wiki, in its own repo <agent>-knowledge (default: all your wikis, "
                                   "in knowledge-share)")
    s.add_argument("--repo", help="GitHub repo name (default knowledge-share, or <agent>-knowledge with --agent; "
                                  "created private) or a git URL")
    s.add_argument("--with", dest="users", nargs="+", default=[], metavar="USER",
                   help="GitHub users to invite (read-only only on an organization's repo)")
    s.set_defaults(fn=_share)

    s = sub.add_parser("sync", help="get someone's shared wikis (sync <GitHub name>), or back up and share yours, "
                                    "on a timer")
    s.add_argument("who", nargs="?", help="GitHub name of the person who shared with you (or a git URL); their wikis "
                                          "arrive as <name>-<wiki>")
    s.add_argument("--root", default=str(DEFAULT_ROOT))
    s.add_argument("--every", help="how often: 15m, 1h, 2h, 1d (5m at least; default 15m)")
    s.add_argument("--prefix", help="name the copies <prefix><wiki> instead of <name>-<wiki>")
    s.add_argument("--readable-by", nargs="+", metavar="AGENT",
                   help="agents allowed to read the new copies (default: all, '*')")
    s.add_argument("--status", action="store_true", help="show the settings and the last run")
    s.add_argument("--off", action="store_true", help="stop the timer and clear the settings")
    s.add_argument("--run", action="store_true", help="one sync now with the saved settings (what the timer runs)")
    s.add_argument("--no-timer", action="store_true", help="save the settings and sync once, but set no timer")
    s.add_argument("--no-index", action="store_true", help="skip building the search index of new copies")
    s.set_defaults(fn=_sync)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
