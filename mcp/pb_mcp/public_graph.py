"""Query-level privacy for query_sparql: user SPARQL runs against a *public view* of the graph, not against Fuseki.

The view is an in-memory Oxigraph store built from the Fuseki dataset with every private triple removed before it
is loaded: triples whose subject or object is a private resource (schema:EmailMessage, pb:accessPolicy other than
pb:Public), triples with a forbidden predicate (articleBody, sender, recipient, email, telephone, ...), literals
known to be private, and blank nodes reachable only from private resources.  So a private value cannot be matched,
selected, filtered on (regex/CONTAINS), reached through variable predicates, property paths, subqueries, VALUES,
DESCRIBE/CONSTRUCT or GRAPH: it simply is not in the data the query sees.  Post-hoc redaction in service.py stays as
defence in depth.

The store lives in a separate worker process (`python -c ... worker_main`) with a memory cap; a query that exceeds the timeout kills the worker,
which is restarted from the same snapshot.  The snapshot is rebuilt whenever the catalog is reloaded.
"""
from __future__ import annotations

import asyncio
import logging
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from typing import Any

log = logging.getLogger("pb_mcp.public_graph")

WORKER_MEMORY_BYTES = int(os.environ.get("PB_SPARQL_WORKER_MEM", "400000000"))  # address-space cap of the query worker
DUMP_QUERY = "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }"


class PublicGraphError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def filter_public(nt: str | bytes, is_private_iri, is_private_literal, forbidden_predicates: set[str],
                  private_types: set[str] = frozenset()) -> tuple[bytes, int, int]:
    """Return (public n-triples, kept, dropped)."""
    import pyoxigraph as ox
    data = nt.encode() if isinstance(nt, str) else nt
    triples = [(q.subject, q.predicate, q.object) for q in ox.parse(data, format=ox.RdfFormat.N_TRIPLES)]
    RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
    private_nodes = {s.value for s, p, o in triples
                     if isinstance(s, ox.NamedNode) and p.value == RDF_TYPE and isinstance(o, ox.NamedNode) and o.value in private_types}

    def priv_iri(n) -> bool:
        return isinstance(n, ox.NamedNode) and (n.value in private_nodes or is_private_iri(n.value))

    # blank nodes hanging off private resources / forbidden predicates are private too (transitively)
    bnode_out: dict[str, list] = {}
    for s, p, o in triples:
        if isinstance(s, ox.BlankNode):
            bnode_out.setdefault(s.value, []).append(o)
    stack = [o.value for s, p, o in triples if isinstance(o, ox.BlankNode) and (priv_iri(s) or p.value in forbidden_predicates)]
    private_bnodes: set[str] = set()
    while stack:
        b = stack.pop()
        if b in private_bnodes:
            continue
        private_bnodes.add(b)
        stack += [o.value for o in bnode_out.get(b, []) if isinstance(o, ox.BlankNode)]

    keep = []
    for s, p, o in triples:
        if p.value in forbidden_predicates or priv_iri(s) or priv_iri(o):
            continue
        if isinstance(s, ox.BlankNode) and s.value in private_bnodes:
            continue
        if isinstance(o, ox.BlankNode) and o.value in private_bnodes:
            continue
        if isinstance(o, ox.Literal) and is_private_literal(o.value):
            continue
        keep.append(ox.Triple(s, p, o))
    out = ox.serialize(keep, format=ox.RdfFormat.N_TRIPLES) if keep else b""
    return out, len(keep), len(triples) - len(keep)


def worker_main(path: str, mem: int) -> None:
    """Child process: load the snapshot, answer one JSON line per JSON-line request on stdin/stdout."""
    import json
    import sys
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    except Exception:
        pass
    import pyoxigraph as ox
    store = ox.Store()
    with open(path, "rb") as f:
        data = f.read()
    if data:
        store.load(data, format=ox.RdfFormat.N_TRIPLES)
    out = sys.stdout

    def send(obj):
        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        out.flush()

    send({"status": "ready", "triples": len(store)})
    for line in sys.stdin:
        try:
            req = json.loads(line)
            r = store.query(req["query"])
            if req["form"] == "ASK":
                send({"status": "ok", "payload": {"boolean": bool(r)}})
            elif req["form"] == "SELECT":
                send({"status": "ok", "payload": r.serialize(format=ox.QueryResultsFormat.JSON).decode()})
            else:
                send({"status": "ok", "payload": r.serialize(format=ox.RdfFormat.N_TRIPLES).decode()})
        except MemoryError:
            send({"status": "err", "payload": "query needs too much memory; add filters or a smaller LIMIT"})
        except Exception as e:
            send({"status": "err", "payload": str(e).split("\n")[0][:200]})


class PublicGraph:
    """Snapshot of the public part of the graph, queried in a worker process."""

    def __init__(self, mem: int = WORKER_MEMORY_BYTES):
        self.mem = mem
        self._nt: bytes | None = None
        self._source = None          # catalog object the snapshot was built from
        self._proc = None
        self._lock = asyncio.Lock()
        self.triples = 0
        self.dropped = 0
        self.built_at = 0.0

    # ---------------------------------------------------------------- snapshot
    async def ensure(self, cat, fuseki, forbidden_predicates: set[str], private_types: set[str]) -> None:
        if self._nt is not None and self._source is cat:
            return
        async with self._lock:
            if self._nt is not None and self._source is cat:
                return
            t0 = time.time()
            raw = await fuseki.raw(DUMP_QUERY, "CONSTRUCT", 120.0)
            nt, kept, dropped = await asyncio.to_thread(
                filter_public, raw, cat.is_private, cat.literal_is_private, forbidden_predicates, private_types)
            self.load(nt, source=cat)
            self.triples, self.dropped = kept, dropped
            log.info("public view built: %d triples kept, %d private dropped, %.1fs", kept, dropped, time.time() - t0)

    def load(self, nt: bytes, source=None) -> None:
        """Replace the snapshot (also used by tests)."""
        self._stop()
        self._nt = nt
        self._source = source
        self.built_at = time.time()

    # ---------------------------------------------------------------- worker
    def _start(self) -> None:
        fd, path = tempfile.mkstemp(prefix="pb-public-", suffix=".nt")
        with os.fdopen(fd, "wb") as f:
            f.write(self._nt or b"")
        p = subprocess.Popen([sys.executable, "-c", "import sys; from pb_mcp.public_graph import worker_main; "
                              "worker_main(sys.argv[1], int(sys.argv[2]))", path, str(self.mem)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), env={**os.environ, "PYTHONUNBUFFERED": "1"})
        try:
            msg = self._read(p, 120)
        finally:
            os.unlink(path)
        if not msg or msg.get("status") != "ready":
            p.kill()
            raise PublicGraphError("backend_unavailable", "public SPARQL view did not start")
        self._proc = p

    @staticmethod
    def _read(p, timeout: float):
        r, _, _ = select.select([p.stdout], [], [], timeout)
        if not r:
            return None
        line = p.stdout.readline()
        return json.loads(line) if line else {"status": "dead"}

    def _stop(self) -> None:
        if self._proc is not None:
            try:
                self._proc.kill()
                self._proc.wait(2)
            except Exception:
                pass
        self._proc = None

    def _run(self, query: str, form: str, timeout: float) -> Any:
        if self._proc is None or self._proc.poll() is not None:
            self._start()
        self._proc.stdin.write((json.dumps({"query": query, "form": form}) + "\n").encode())
        self._proc.stdin.flush()
        msg = self._read(self._proc, timeout)
        if msg is None:
            self._stop()  # kill the runaway query; the next call restarts the worker
            raise PublicGraphError("timeout", f"query did not finish in {timeout:.0f} s; simplify it or add a LIMIT")
        if msg.get("status") == "dead":
            self._stop()
            raise PublicGraphError("backend_error", "query worker crashed (too much memory?); simplify the query")
        if msg["status"] != "ok":
            raise PublicGraphError("invalid_query", msg["payload"])
        return msg["payload"]

    async def query(self, query: str, form: str, timeout: float) -> Any:
        if self._nt is None:
            raise PublicGraphError("backend_unavailable", "public SPARQL view is not loaded yet; retry in a minute")
        async with self._lock:
            out = await asyncio.to_thread(self._run, query, form, timeout)
        return json.loads(out) if form == "SELECT" else out

    def close(self) -> None:
        self._stop()
