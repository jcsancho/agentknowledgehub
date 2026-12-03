"""Small client for the memory MCP server over HTTP (tests)."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def start_server(root: Path, port: int, log: Path | None = None) -> subprocess.Popen:
    out = open(log, "w") if log else subprocess.DEVNULL
    proc = subprocess.Popen([sys.executable, "-m", "agentknowledgehub", "serve", "--http", "--root", str(root),
                             "--port", str(port)], stdout=out, stderr=out)
    for _ in range(600):                       # first start may embed every page
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError(f"server exited {proc.returncode}")
            time.sleep(0.2)
    proc.kill()
    raise RuntimeError("server did not start")


@asynccontextmanager
async def connect(port: int, token: str | None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(60, read=600)) as http:
        async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as streams:
            read, write = streams[0], streams[1]
            async with ClientSession(read, write) as s:
                await s.initialize()
                yield s


async def call(s: ClientSession, tool: str, **args):
    """Call a tool; return its parsed result, or raise RuntimeError with the tool's error text."""
    r = await s.call_tool(tool, args)
    text = "".join(getattr(c, "text", "") for c in r.content)
    if r.is_error if hasattr(r, "is_error") else getattr(r, "isError", False):
        raise RuntimeError(text)
    sc = getattr(r, "structured_content", None) or getattr(r, "structuredContent", None)
    if sc is not None:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    try:
        return json.loads(text)
    except ValueError:
        return text
