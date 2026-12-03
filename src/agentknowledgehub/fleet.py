"""Fleet memory core: one service, one index per agent, Markdown as truth.

    mem = FleetMemory(root, agent="research")     # identity fixed at open, not a call parameter
    mem.search("question")                          # own namespace only (default, cheapest)
    mem.search("question", scope="all")             # every namespace the agent may read, top-k each
    mem.search("question", scope=["trading"])       # named namespaces
    mem.write("wiki/notes/x.md", text)              # own namespace: Markdown file + reindex of that page
    mem.write("wiki/notes/x.md", text, ns="trading")  # other namespace: a proposal for the owner
    FleetMemory(root, "trading").review(pid, accept=True)  # only the owner applies it

Layout: <root>/<ns>/wiki/**.md is the source of truth (another pages folder per namespace via
<root>/layout.json, see vault.py). <root>/.index/<ns>.db (SQLite FTS5) and
<ns>.npy + <ns>.json (bge-small vectors, chunk list) are per-namespace and rebuildable, so an own-scope
search touches only its own index. Cross-agent writes never touch another agent's files directly:
they wait in <root>/.index/proposals.db until the owner accepts them, and the accepted write goes
into the owner's Markdown, so a rebuild keeps it.

Policy (<root>/.index/acl.json, optional): {"<ns>": {"read": ["*"], "propose": ["*"]}} names who may
read or propose into each namespace ("*" = every agent). Default: closed. An agent always reads and writes
its own namespace; another namespace is readable or open to proposals only when acl.json lists the caller.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .textutil import chunk_page, terms
from .vault import is_page_rel, list_pages, safe_page_file

POOL = 30                  # candidates from each side before fusion
RRF_K = 60
REFRESH_SECS = 2.0       # an index re-checks its files at most this often (0 = before every search)
COMPACT_MIN_DEAD = 500   # compact when dead rows exceed this and outnumber live ones
EMBED = "BAAI/bge-small-en-v1.5"
QPREFIX = "Represent this sentence for searching relevant passages: "
FILL_BATCH = 256          # chunks embedded per step by the background filler
BACKGROUND = False       # True in the server: a missing index answers by keyword at once, vectors follow
LOCK = threading.RLock()  # one lock for every index in the process (memservice uses the same one)
FILL_RETRIES = (5, 20, 60)  # seconds between attempts after an embedding failure, then the filler gives up
_MODEL = None
_MODEL_LOCK = threading.Lock()


def model():
    global _MODEL
    with _MODEL_LOCK:                          # the filler and a search may ask at the same time: load once
        if _MODEL is None:
            import contextlib
            from fastembed import TextEmbedding
            cache = os.environ.get("FASTEMBED_CACHE_PATH") or str(Path.home() / ".cache" / "agentknowledgehub" / "models")
            with contextlib.redirect_stdout(sys.stderr):   # stdio servers: stdout carries the MCP protocol only
                _MODEL = TextEmbedding(EMBED, cache_dir=cache)
    return _MODEL


def embed(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, 384), dtype="float32")
    m = np.array(list(model().embed(texts, batch_size=FILL_BATCH)), dtype="float32")
    return m / np.linalg.norm(m, axis=1, keepdims=True)


class Denied(PermissionError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ckey(c: dict) -> str:
    return hashlib.sha1(f"{c['title']}\n{c['text']}".encode()).hexdigest()


def _atomic(path: Path, data: bytes | str | np.ndarray | dict):
    """Write a file so a crash leaves the old or the new version, never a torn one. A dict of arrays is an .npz."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as f:
        if isinstance(data, dict):
            np.savez(f, **data)
        elif isinstance(data, np.ndarray):
            np.save(f, data)
        else:
            f.write(data.encode() if isinstance(data, str) else data)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


class Index:
    """One namespace's index: FTS5 table + vector matrix + chunk list. Dead rows stay masked.

    A manifest (<ns>.files.json: page -> [mtime_ns, size, sha256]) records what was indexed, so refresh()
    picks up pages edited, added, renamed or deleted on disk by anything (an agent's Edit tool, git, a sync),
    not only writes made through the server. A changed mtime with the same content costs a hash, no embedding.

    Vectors may lag the chunks: mat holds vectors for chunks[:len(mat)] only. Search then fuses keyword hits over
    every chunk with vector hits over the embedded ones, and a background thread embeds the rest (chunks are only
    appended, never reordered, until the vectors are complete). The lag survives a restart: load() resumes it.
    The vector file stores each vector's chunk key next to it (one atomic .npz), so a load accepts the vectors only
    if they match chunks[:len(mat)] and a rebuild reuses a vector only for the exact chunk text it was made from."""

    def __init__(self, root: Path, ns: str):
        self.root, self.ns = root, ns
        d = root / ".index"
        d.mkdir(parents=True, exist_ok=True)
        self.db, self.npy, self.meta = d / f"{ns}.db", d / f"{ns}.npy", d / f"{ns}.json"
        self.files_path = d / f"{ns}.files.json"
        self.mat, self.chunks, self.files, self.checked = None, None, None, 0.0
        self.gen, self.filling, self.fill_error = 0, False, None

    @property
    def pending(self) -> int:
        """Chunks still waiting for a vector."""
        return 0 if self.chunks is None else len(self.chunks) - len(self.mat)

    def _read_vectors(self) -> tuple[np.ndarray, list[str] | None]:
        """(vectors, their chunk keys). keys is None for an index written before keys were stored."""
        with open(self.npy, "rb") as f:
            z = np.load(f, allow_pickle=False)
            if isinstance(z, np.ndarray):
                return z, None
            return z["mat"].reshape(-1, 384), [str(x) for x in z["keys"]]

    def _old_vectors(self) -> dict[str, np.ndarray]:
        """Vectors of the index on disk (plus those embedded in memory and not yet saved), by the chunk key stored
        with each vector, so a rebuild re-embeds only new or changed text and never pairs a vector with other text."""
        out = {}
        try:
            mat, keys = self._read_vectors()
            if keys is not None and len(keys) == len(mat):
                out = {k: v for k, v in zip(keys, mat) if v.any()}     # zero = a dead chunk never embedded
        except (OSError, ValueError, KeyError):
            pass
        if self.chunks is not None and self.mat is not None:
            out.update({_ckey(c): self.mat[i] for i, c in enumerate(self.chunks[:len(self.mat)]) if c["alive"]})
        return out

    def _scan(self) -> dict[str, tuple[Path, int, int]]:
        out = {}
        for rel, p in list_pages(self.root, self.ns):
            try:
                st = p.stat()
            except OSError:
                continue
            out[rel] = (p, st.st_mtime_ns, st.st_size)
        return out

    def build(self, vectors: np.ndarray | None = None, background: bool | None = None) -> dict:
        """Rebuild from the files. Vectors of unchanged chunk text are reused. background (default: BACKGROUND):
        return as soon as the keyword index is ready and embed the remaining chunks in a thread."""
        with LOCK:
            return self._build(vectors, BACKGROUND if background is None else background)

    def _build(self, vectors, background) -> dict:
        t0 = time.time()
        files, texts = {}, []
        for rel, (p, mt, sz) in self._scan().items():
            try:
                data = p.read_bytes()
            except OSError:                       # vanished since the scan: the next refresh sees it
                continue
            files[rel] = [mt, sz, _sha(data)]
            texts.append((rel, data.decode("utf-8", "replace")))
        cs = [c for rel, text in texts for c in chunk_page(rel, text)]
        for c in cs:
            c["alive"] = True
        if vectors is not None and len(vectors) == len(cs):
            mat, reused = vectors, len(cs)
        else:
            old = self._old_vectors()
            have = [c for c in cs if _ckey(c) in old]
            cs = have + [c for c in cs if _ckey(c) not in old]       # embedded chunks first: mat is a prefix
            mat = np.array([old[_ckey(c)] for c in have], dtype="float32").reshape(len(have), 384)
            reused = len(have)
            if not background and len(cs) > len(mat):
                mat = np.vstack([mat, embed([f"{c['title']}\n{c['text']}" for c in cs[len(mat):]])])
        self.db.unlink(missing_ok=True)
        con = sqlite3.connect(self.db)
        con.execute("create virtual table chunk using fts5(page unindexed, title, text, tokenize='porter unicode61')")
        con.executemany("insert into chunk(rowid, page, title, text) values (?,?,?,?)",
                        [(i, c["page"], c["title"], c["text"]) for i, c in enumerate(cs)])
        con.commit(); con.close()
        self._save(mat, cs, files)
        self.mat, self.chunks, self.files, self.checked = mat, cs, files, time.time()
        self.gen += 1
        self._start_filler()
        return {"ns": self.ns, "pages": len(files), "chunks": len(cs), "reused_vectors": reused,
                "pending_vectors": self.pending, "seconds": round(time.time() - t0, 2)}

    def _start_filler(self):
        """Start the background embedder if vectors are pending and none runs (the flag, set and cleared under
        LOCK, closes the gap where a finishing thread is still alive but has already decided to stop)."""
        with LOCK:
            if self.pending and not self.filling:
                self.filling = True
                threading.Thread(target=self._fill, name=f"embed-{self.ns}", daemon=True).start()

    def _fill(self):
        """Embed the chunks that have no vector yet, a batch at a time, without holding the lock while embedding.
        Dead chunks (replaced while pending) get a zero vector: they are never searched or reused. An embedding
        failure is retried after FILL_RETRIES seconds, then recorded in fill_error (search reports it) and the filler
        stops; the next write, search or load starts it again. Any other error (a failed save) stops it the same way."""
        try:
            self._fill_loop()
        except Exception as e:
            with LOCK:
                self.fill_error, self.filling = f"{type(e).__name__}: {e}"[:300], False
            print(f"[fleetmem] embedding {self.ns} stopped: {self.fill_error}", file=sys.stderr, flush=True)

    def _fill_loop(self):
        steps, fails = 0, 0
        while True:
            with LOCK:
                n = len(self.mat)
                if n >= len(self.chunks):
                    self._save(self.mat, self.chunks, self.files)
                    self.filling, self.fill_error = False, None
                    return
                gen = self.gen
                part = self.chunks[n:n + FILL_BATCH]
            live = [i for i, c in enumerate(part) if c["alive"]]
            try:
                got = embed([f"{part[i]['title']}\n{part[i]['text']}" for i in live])
            except Exception as e:
                if fails < len(FILL_RETRIES):
                    print(f"[fleetmem] embedding {self.ns} failed ({e!r}); retry in {FILL_RETRIES[fails]} s",
                          file=sys.stderr, flush=True)
                    time.sleep(FILL_RETRIES[fails]); fails += 1
                    continue
                with LOCK:
                    self.fill_error = f"{type(e).__name__}: {e}"[:300]
                    self.filling = False
                print(f"[fleetmem] embedding {self.ns} stopped: {self.fill_error}", file=sys.stderr, flush=True)
                return
            fails = 0
            vecs = np.zeros((len(part), 384), dtype="float32")
            if live:
                vecs[live] = got
            with LOCK:
                if self.gen != gen or len(self.mat) != n:   # rebuilt or compacted meanwhile: start over
                    continue
                self.mat = np.vstack([self.mat, vecs])
                steps += 1
                if steps % 20 == 0:                       # a restart resumes from here
                    self._save(self.mat, self.chunks, self.files)

    def wait_vectors(self, timeout: float = 1800) -> bool:
        """Block until every chunk has a vector (benchmarks score full hybrid search only). False on timeout or
        when the filler gave up (fill_error)."""
        t0 = time.time()
        self.load()
        self._start_filler()
        while time.time() - t0 < timeout:
            with LOCK:
                if not self.pending:
                    return True
                if self.fill_error and not self.filling:
                    return False
            time.sleep(0.5)
        return False

    def _save_vectors(self, mat, chunks):
        _atomic(self.npy, {"mat": np.asarray(mat, dtype="float32").reshape(len(mat), 384),
                           "keys": np.array([_ckey(c) for c in chunks[:len(mat)]], dtype="U40")})

    def _save(self, mat, chunks, files):
        self._save_vectors(mat, chunks)
        _atomic(self.meta, json.dumps(chunks))
        _atomic(self.files_path, json.dumps(files))

    def _consistent(self, mat, chunks, keys=None) -> bool:
        """Vectors match the chunks (by stored key; an old keyless file must cover every chunk) and the FTS rows
        match the live chunks. A torn write between the vector, chunk and db files fails here and rebuilds."""
        if len(mat) > len(chunks) or (len(mat) and mat.shape[1:] != (384,)):
            return False
        if keys is None:
            if len(mat) != len(chunks):
                return False
        elif len(keys) != len(mat) or keys != [_ckey(c) for c in chunks[:len(mat)]]:
            return False
        con = sqlite3.connect(self.db)
        try:
            n, top = con.execute("select count(*), max(rowid) from chunk").fetchone()
        finally:
            con.close()
        return n == sum(1 for c in chunks if c["alive"]) and (top is None or top < len(chunks))

    def load(self):
        with LOCK:
            return self._load()

    def _load(self):
        if self.chunks is None:
            try:                                  # no manifest (an old index), or torn / misaligned files: rebuild
                (mat, keys), chunks = self._read_vectors(), json.loads(self.meta.read_text())
                files = json.loads(self.files_path.read_text())
                ok = self._consistent(mat, chunks, keys)
            except (OSError, ValueError, KeyError, sqlite3.Error):
                ok = False
            if ok:
                self.mat, self.chunks, self.files = mat.reshape(len(mat), 384), chunks, files
                self._start_filler()                  # vectors left pending by an earlier run
            else:
                self._build(None, BACKGROUND)
        return self

    def refresh(self, force: bool = False) -> dict:
        """Bring the index in line with the files on disk. Stat-only unless a file's mtime or size changed."""
        with LOCK:
            return self._refresh(force)

    def _refresh(self, force: bool) -> dict:
        self.load()
        if not force and time.time() - self.checked < REFRESH_SECS:
            return {"checked": False}
        self.checked = time.time()
        disk = self._scan()
        files = dict(self.files)
        changed: dict[str, str | None] = {}
        for rel, (p, mt, sz) in disk.items():
            old = files.get(rel)
            if old and old[0] == mt and old[1] == sz:
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            sha = _sha(data)
            files[rel] = [mt, sz, sha]
            if not (old and old[2] == sha):           # touched with the same content: no re-embedding
                changed[rel] = data.decode("utf-8", "replace")
        for rel in [r for r in files if r not in disk]:
            del files[rel]
            changed[rel] = None
        if changed:
            self._replace(changed, files)             # state and manifest move only if embedding succeeds
        elif files != self.files:
            _atomic(self.files_path, json.dumps(files))
            self.files = files
        self._maybe_compact()
        return {"checked": True, "changed": sorted(r for r, t in changed.items() if t is not None),
                "deleted": sorted(r for r, t in changed.items() if t is None)}

    def search(self, question: str, qvec: np.ndarray | None, k: int) -> list[dict]:
        """Keyword hits over every chunk fused with vector hits over the embedded ones (qvec None: keyword only)."""
        ts = terms(question)
        with LOCK:                                    # db, chunks and vectors read together: writers hold LOCK too
            self.load()
            mat, chunks = self.mat, self.chunks
            con = sqlite3.connect(self.db)
            try:
                f = [r[0] for r in con.execute("select rowid from chunk where chunk match ? order by "
                                               "bm25(chunk, 0, 2.0, 1.0) limit ?",
                                               (" OR ".join(f'"{t}"' for t in ts), POOL))] if ts else []
            finally:
                con.close()
        f = [i for i in f if i < len(chunks)]
        v = []
        if qvec is not None and len(mat):
            sims = mat @ qvec
            v = [int(i) for i in np.argsort(-sims) if chunks[i]["alive"]][:POOL]
        sc: dict[int, float] = {}
        for lst in (f, v):
            for r, i in enumerate(lst):
                sc[i] = sc.get(i, 0.0) + 1.0 / (RRF_K + r + 1)
        top = sorted(sc, key=lambda i: -sc[i])[:k]
        return [{"ns": self.ns, "page": chunks[i]["page"], "title": chunks[i]["title"],
                 "text": chunks[i]["text"], "score": round(sc[i], 5)} for i in top]

    def _replace(self, pages: dict[str, str | None], files: dict):
        """Replace the chunks of several pages (None = deleted) with one embedding call and one save.
        Embeds first: if that fails nothing has changed, and the pages stay due for the next refresh.
        While vectors are pending the new chunks just join the queue (the filler embeds them)."""
        new = [c for rel, text in pages.items() if text for c in chunk_page(rel, text)]
        lagging = self.pending > 0
        vecs = embed([f"{c['title']}\n{c['text']}" for c in new]) if new and not lagging else None
        chunks = [dict(c, alive=c["alive"] and c["page"] not in pages) for c in self.chunks]
        start = len(chunks)
        chunks += [dict(c, alive=True) for c in new]
        mat = np.vstack([self.mat, vecs]) if vecs is not None else self.mat
        con = sqlite3.connect(self.db)
        try:
            con.executemany("delete from chunk where page = ?", [(rel,) for rel in pages])
            con.executemany("insert into chunk(rowid, page, title, text) values (?,?,?,?)",
                            [(start + j, c["page"], c["title"], c["text"]) for j, c in enumerate(new)])
            self._save(mat, chunks, files)            # files first, then commit: a crash in between rebuilds
            con.commit()
        finally:
            con.close()
        self.mat, self.chunks, self.files = mat, chunks, files
        self._start_filler()

    def _maybe_compact(self):
        """Drop dead rows once they dominate (no re-embedding). Chunk numbers change, so older index-mode refs go
        stale and memory_get says so."""
        dead = sum(1 for c in self.chunks if not c["alive"])
        if self.pending or dead <= COMPACT_MIN_DEAD or dead <= len(self.chunks) - dead:
            return
        keep = [i for i, c in enumerate(self.chunks) if c["alive"]]
        cs, mat = [self.chunks[i] for i in keep], self.mat[keep] if keep else self.mat[:0]
        con = sqlite3.connect(self.db)
        con.execute("delete from chunk")
        con.executemany("insert into chunk(rowid, page, title, text) values (?,?,?,?)",
                        [(i, c["page"], c["title"], c["text"]) for i, c in enumerate(cs)])
        self._save_vectors(mat, cs)
        _atomic(self.meta, json.dumps(cs))
        con.commit(); con.close()
        self.chunks, self.mat = cs, mat
        self.gen += 1

    def reindex_page(self, rel: str, text: str | None):
        """Replace one page's chunks (text None = page deleted) and record its file in the manifest."""
        with LOCK:
            self._reindex_page(rel, text)

    def _reindex_page(self, rel: str, text: str | None):
        self.load()
        files = dict(self.files)
        p = safe_page_file(self.root, self.ns, rel)
        if text is not None and p.is_file():
            st, data = p.stat(), p.read_bytes()
            files[rel] = [st.st_mtime_ns, st.st_size, _sha(data)]
        else:
            files.pop(rel, None)
        self._replace({rel: text or None}, files)


def _exists(root, ns, rel) -> bool:
    try:
        return safe_page_file(root, ns, rel).exists()
    except PermissionError:
        return True


class FleetMemory:
    _indexes: dict[tuple[str, str], Index] = {}   # shared across handles in one process (the service)

    def __init__(self, root: Path, agent: str):
        self.root, self.agent = Path(root), agent
        if not (self.root / agent).is_dir():
            raise ValueError(f"unknown agent namespace: {agent}")
        (self.root / ".index").mkdir(parents=True, exist_ok=True)
        acl = self.root / ".index" / "acl.json"
        try:
            self.acl = json.loads(acl.read_text()) if acl.exists() else {}
        except (OSError, ValueError):
            self.acl = {}                         # unreadable acl.json: closed, not a crash

    # ---- namespaces and policy ----
    def namespaces(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and not p.name.startswith("."))

    def _allowed(self, ns: str, right: str) -> bool:
        if ns == self.agent:
            return True
        entry = self.acl.get(ns) if isinstance(self.acl, dict) else None
        who = entry.get(right) if isinstance(entry, dict) else None
        if not isinstance(who, list):             # missing or malformed entry: closed
            return False
        return any(isinstance(x, str) and x in ("*", self.agent) for x in who)

    def index(self, ns: str) -> Index:
        key = (str(self.root), ns)
        if key not in self._indexes:
            self._indexes[key] = Index(self.root, ns)
        return self._indexes[key]

    # ---- read ----
    def search(self, question: str, scope: str | list[str] = "own", k: int = 8, per_ns: int = 3) -> dict:
        """own: top-k of the caller's index. all / list: top per_ns from each readable namespace,
        own namespace first, every hit labelled with its namespace."""
        t0 = time.time()
        if scope == "own":
            targets = [self.agent]
        else:
            known = self.namespaces()
            asked = known if scope == "all" else list(dict.fromkeys([scope] if isinstance(scope, str) else scope))
            unknown = [ns for ns in asked if ns not in known]
            if unknown:
                raise ValueError(f"unknown namespaces: {unknown}")
            denied = [ns for ns in asked if not self._allowed(ns, "read")]
            if denied and scope != "all":
                raise Denied(f"{self.agent} may not read {denied}")
            targets = [self.agent] * (self.agent in asked) + [ns for ns in asked
                                                              if ns != self.agent and ns not in denied]
        qv, hits, building, errors = None, [], [], {}
        for ns in targets:
            idx = self.index(ns)
            idx.refresh()                           # pick up edits made outside the server
            if idx.pending:
                building.append(ns)
                idx._start_filler()                 # restarts a filler that stopped after an embedding failure
                if idx.fill_error:
                    errors[ns] = idx.fill_error
            if qv is None and len(idx.mat):         # keyword-only indexes never load the embedding model
                qv = np.array(list(model().embed([QPREFIX + question]))[0], dtype="float32")
                qv /= np.linalg.norm(qv)
            hits += idx.search(question, qv if len(idx.mat) else None, k if len(targets) == 1 else per_ns)
        out = {"hits": hits, "namespaces": targets, "ms": round(1000 * (time.time() - t0), 1)}
        if building:
            out["vectors_building"] = building      # those indexes answer partly by keyword until done
        if errors:
            out["vector_errors"] = errors
        return out

    # ---- write ----
    def _proposals(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.root / ".index" / "proposals.db")
        con.execute("create table if not exists proposal(id integer primary key, ns text, page text, "
                    "text text, author text, created real, status text default 'pending', reviewed real)")
        return con

    def write(self, rel: str, text: str, ns: str | None = None) -> dict:
        ns = ns or self.agent
        if not is_page_rel(self.root, ns, rel):
            raise ValueError("pages are wiki/**.md (not index.md, log.md, CLAUDE.md or dot-folders)")
        if ns == self.agent:
            return self._apply(ns, rel, text, author=self.agent)
        if ns not in self.namespaces():
            raise ValueError(f"unknown namespace: {ns}")
        if not self._allowed(ns, "propose"):
            raise Denied(f"{self.agent} may not propose to {ns}")
        con = self._proposals()
        cur = con.execute("insert into proposal(ns, page, text, author, created) values (?,?,?,?,?)",
                          (ns, rel, text, self.agent, time.time()))
        con.commit(); pid = cur.lastrowid; con.close()
        return {"status": "proposed", "id": pid, "ns": ns, "page": rel}

    def _apply(self, ns: str, rel: str, text: str, author: str) -> dict:
        t0 = time.time()
        self.index(ns).load()               # build from disk before the new file exists (no double indexing)
        p = safe_page_file(self.root, ns, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p = safe_page_file(self.root, ns, rel)          # again, now that the folders exist
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(text)
        os.replace(tmp, p)
        self.index(ns).reindex_page(rel, text)
        return {"status": "written", "ns": ns, "page": rel, "author": author,
                "ms": round(1000 * (time.time() - t0), 1)}

    def pending(self) -> list[dict]:
        con = self._proposals()
        rows = con.execute("select id, page, text, author, created from proposal where ns = ? and status = 'pending'",
                           (self.agent,)).fetchall()
        con.close()
        return [{"id": i, "page": p, "text": t, "author": a, "created": c,
                 "replaces_existing": _exists(self.root, self.agent, p)} for i, p, t, a, c in rows]

    def review(self, pid: int, accept: bool) -> dict:
        con = self._proposals()
        row = con.execute("select ns, page, text, author, status from proposal where id = ?", (pid,)).fetchone()
        if not row:
            raise KeyError(pid)
        ns, rel, text, author, status = row
        if ns != self.agent:
            raise Denied(f"only {ns} reviews its proposals")
        if status != "pending":
            raise ValueError(f"proposal {pid} is {status}")
        out = self._apply(ns, rel, text, author=author) if accept else {"status": "rejected", "id": pid}
        con.execute("update proposal set status = ?, reviewed = ? where id = ?",   # only after a successful apply
                    ("accepted" if accept else "rejected", time.time(), pid))
        con.commit(); con.close()
        return out
