"""PeopleBalkans MCP v2 server (official python SDK `mcp`, FastMCP, Streamable HTTP).

Endpoint: http://127.0.0.1:7353/mcp  (public: https://<PB_PUBLIC_BASE_URL host>/mcp via nginx;
a legacy path prefix such as /pb is supported through X-Forwarded-Prefix)
"""
from __future__ import annotations

import contextlib
import json
import logging
import time
from typing import Annotated, Literal, Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from urllib.parse import urlsplit
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from . import models as M
from .config import get_settings
from .service import Service, ToolFailure
from .backends import BackendError
from .ns import InvalidId
from .auth import AuthMiddleware, RateLimiter, TokenStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


class _AccessLogQueryFilter(logging.Filter):
    """uvicorn access log: replace the query string with its parameter names (a pasted token or an
    authorization code must never end up in the log via a URL)."""

    def filter(self, record):
        try:
            args = list(record.args)
            if len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
                from urllib.parse import parse_qsl
                path, _, q = args[2].partition("?")
                names = ",".join(dict.fromkeys(k for k, _ in parse_qsl(q, keep_blank_values=True)))[:200]
                args[2] = f"{path}?[{names}]"
                record.args = tuple(args)
        except Exception:
            pass
        return True


logging.getLogger("uvicorn.access").addFilter(_AccessLogQueryFilter())
log = logging.getLogger("pb_mcp")

settings = get_settings()
svc = Service(settings)

INSTRUCTIONS = """PeopleBalkans is a knowledge graph of the Balkan tech community (Serbia and neighbours): people,
organizations, events, talks, venues, products, topics and quotes. The source of truth is an RDF graph; search uses a
hybrid (BM25 + vector + reranker) index.

Typical flow: search -> get_profile (people, organizations, places) or get_talk (talks, events) -> connections.
Use find_events for events filtered by topic/city/organizer/dates, ask for a short sourced answer, and query_sparql
(read-only) for exact selections.

Language rules:
- Always reply to the user in the language of the user's question (Russian, English, Serbian, ...).
- Tools return graph data as stored, in its original language (often Russian, Serbian or English); do not expect
  the tools to translate it. Translate or summarize it yourself in the user's language, keep names and titles as
  they are (or give the original in parentheses).
- ask is the exception: its answer is generated in the language of the question (or of its lang argument).

Always cite the ids from tool results (e.g. [person_pavel_katurov]). Contact details (emails, phone numbers) are
masked and private correspondence is never returned."""

hosts = [h.strip() for h in settings.public_hosts.split(",") if h.strip()]
_base_host = urlsplit(settings.public_base_url).hostname if settings.public_base_url else None
if _base_host and _base_host not in hosts:
    hosts.append(_base_host)
security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"] + hosts + [f"{h}:*" for h in hosts],
    allowed_origins=["http://127.0.0.1:*", "http://localhost:*"] + [f"https://{h}" for h in hosts] + [f"https://{h}:*" for h in hosts],
)


@contextlib.asynccontextmanager
async def lifespan(app):
    try:
        await svc.catalog.get()
    except Exception as e:  # start anyway; tools will report backend errors
        log.warning("catalog not loaded at startup: %s", type(e).__name__)
    yield


mcp = FastMCP(
    name="PeopleBalkans",
    instructions=INSTRUCTIONS,
    host=settings.mcp_host,
    port=settings.mcp_port,
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=False,
    transport_security=security,
    lifespan=lifespan,
)

mcp._mcp_server.version = __version__  # report our version in serverInfo (FastMCP 1.x has no ctor arg)

RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _fail(e: Exception) -> ToolError:
    if isinstance(e, ToolFailure):
        return ToolError(e.render())
    if isinstance(e, BackendError):
        return ToolError(f"{e.code}: {e.message}. Hint: retry later")
    if isinstance(e, InvalidId):
        return ToolError(f"invalid_argument: {e}")
    log.exception("internal error")
    return ToolError(f"internal_error: {type(e).__name__}. Hint: retry or simplify the request")


IdArg = Annotated[str, Field(min_length=1, max_length=300,
                             description="Entity id: slug (person_pavel_katurov), CURIE (pbe:person_pavel_katurov), full IRI "
                                         "(https://teamsbalkans.teamof.top/entity/...) or uuid; an exact name is accepted too")]
DateArg = Annotated[Optional[str], Field(None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$", description="Date YYYY-MM-DD (or YYYY, YYYY-MM), e.g. 2026-01-01")]


@mcp.tool(annotations=RO, title="Hybrid search")
async def search(
    query: Annotated[str, Field(min_length=1, max_length=500, description="Name, topic or question in any language, e.g. 'Pavel Katurov', 'Павел Катуров', 'firmware hacking', 'GITEX AI Belgrade'")],
    type: Annotated[Literal["all", "entity", "event", "talk", "block", "quote"], Field(description="What to search: all | entity (people, organizations, places, products) | event | talk | block (fragments of texts/transcripts) | quote")] = "all",
    city: Annotated[Optional[str], Field(None, max_length=100, description="City filter; any spelling works (Belgrade/Beograd/Београд/Белград, Novi Sad, Niš, Online...)")] = None,
    date_from: DateArg = None,
    date_to: DateArg = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Number of results (1-50)")] = 10,
    alpha: Annotated[float, Field(ge=0.0, le=1.0, description="Hybrid balance: 0 = keyword (BM25) only, 1 = vector only")] = 0.5,
    offset: Annotated[int, Field(ge=0, le=500, description="Pagination offset")] = 0,
) -> M.SearchResult:
    """Hybrid search (BM25 + vector + reranker) over entities, events, talks, text fragments and quotes.
    An exact name/alias match always comes first; every hit says why it matched. Titles and snippets are returned
    as stored (original language). Next step: pass a hit id to get_profile (people/organizations/places) or
    get_talk (talks/events)."""
    try:
        return await svc.search(query, type, city, date_from, date_to, limit, alpha, offset)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Entity profile")
async def get_profile(
    id: IdArg,
    detail: Annotated[Literal["short", "full"], Field(description="short: summary (up to 8 relations per group); full: all relations, timeline and all sources")] = "short",
) -> M.Profile:
    """Profile of a person, organization, place, product or event: names and aliases, roles, relations in both
    directions (talks given, participation, organizing, staff, events at a venue...), timeline and sources
    (dcterms:source). Data is returned as stored (original language). Use after search; for a talk with its text
    and quotes use get_talk."""
    try:
        return await svc.get_profile(id, detail)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Find events")
async def find_events(
    topic: Annotated[Optional[str], Field(None, max_length=200, description="Topic in any language, e.g. 'AI agents', 'reverse engineering', 'взлом прошивок'")] = None,
    city: Annotated[Optional[str], Field(None, max_length=100, description="City, any spelling: Belgrade/Beograd, Novi Sad, Niš, Online ...")] = None,
    organizer: Annotated[Optional[str], Field(None, max_length=200, description="Organizer, venue or series: id (org_startit) or name ('Startit AI Hub')")] = None,
    date_from: DateArg = None,
    date_to: DateArg = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Page size")] = 20,
    offset: Annotated[int, Field(ge=0, description="Pagination offset")] = 0,
    include_talks: Annotated[bool, Field(description="Include individual talks (Talk), not only events")] = True,
    sort: Annotated[Literal["date_desc", "date_asc", "relevance"], Field(description="Sort order: date_desc (newest first), date_asc, relevance")] = "date_desc",
) -> M.EventsResult:
    """Events and talks filtered by topic, city, organizer/venue/series and dates, no SPARQL needed.
    Returns dates, location, organizers, speakers and the parent event (names as stored). Details: get_talk(id)."""
    try:
        return await svc.find_events(topic, city, organizer, date_from, date_to, limit, offset, include_talks, sort)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Connections")
async def connections(
    a: IdArg,
    b: IdArg,
    max_hops: Annotated[int, Field(ge=1, le=5, description="Maximum path length (1-5)")] = 3,
    max_paths: Annotated[int, Field(ge=1, le=10, description="How many shortest paths to return")] = 3,
) -> M.ConnectionsResult:
    """Shortest paths in the graph between two entities (people, organizations, events, venues), with the
    predicate and direction of every step. Example: connections('person_pavel_katurov', 'org_startit')."""
    try:
        return await svc.connections(a, b, max_hops, max_paths)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Talk or event details")
async def get_talk(
    id: IdArg,
    transcript_offset: Annotated[int, Field(ge=0, description="First text/transcript block to return")] = 0,
    transcript_blocks: Annotated[int, Field(ge=0, le=100, description="Number of text blocks to return (0 = no text)")] = 20,
) -> M.Talk:
    """Talk or event: speakers and moderators, parent event, venue, organizers, videos and documents, the
    text/transcript (paged) and quotes, all as stored (original language). Get the id from search(type='talk'),
    find_events or get_profile."""
    try:
        return await svc.get_talk(id, transcript_offset, transcript_blocks)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False), title="Ask the analyst")
async def ask(
    question: Annotated[str, Field(min_length=3, max_length=1000, description="Question in natural language, any language, e.g. 'Who spoke at Startit AI Hub in November 2026?' or 'Кто выступал на Startit AI Hub в ноябре 2026?'")],
    max_sources: Annotated[int, Field(ge=3, le=12, description="How many search hits to give the model as sources")] = 8,
    lang: Annotated[Optional[str], Field(None, pattern=r"^[a-z]{2}$", description="Answer language as an ISO 639-1 code (en, ru, sr, ...). Omit to answer in the language of the question")] = None,
) -> M.AskResult:
    """Short answer generated by an LLM strictly from sources found in the graph; every claim cites the id of an
    entity/source. The answer is written in the language of the question (or in lang). Fails with
    llm_unavailable if the LLM is down; then use search / get_profile."""
    try:
        return await svc.ask(question, max_sources, lang)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="SPARQL (read-only)")
async def query_sparql(
    query: Annotated[str, Field(min_length=5, max_length=20000, description="SELECT / ASK / CONSTRUCT / DESCRIBE. Prefixes pbe: (entities), pb: (ontology), schema:, dcterms:, rdfs:, owl: are added automatically. Example: SELECT ?t ?n WHERE { ?t a pb:Talk ; schema:name ?n } LIMIT 5")],
    limit: Annotated[int, Field(ge=1, le=1000, description="Default/maximum LIMIT for the query")] = 100,
) -> M.SparqlResult:
    """Exact read-only SPARQL over the public part of the PeopleBalkans graph. UPDATE, SERVICE, FROM, GRAPH data,
    LOAD are not available; a LIMIT is enforced, timeout 10 s. Private resources (emails, letters) and contact
    predicates are not part of the queryable data at all; IRIs are shortened to CURIEs, literals returned as stored."""
    try:
        return await svc.query_sparql(query, limit)
    except Exception as e:
        raise _fail(e)


# ---------------------------------------------------------------- resources
def profile_markdown(p: M.Profile) -> str:
    lines = [f"# {p.name}", f"`{p.id}` · {p.type} · {p.iri}", ""]
    if p.also_known_as:
        lines.append("Also known as: " + "; ".join(p.also_known_as))
    if p.description:
        lines += ["", p.description]
    for k, v in p.attributes.items():
        lines.append(f"- **{k}**: {'; '.join(v)}")
    if p.links:
        lines.append("- **links**: " + " ".join(p.links))
    for g in p.relations:
        lines += ["", f"## {g.title} ({g.total})"]
        for it in g.items:
            lines.append(f"- {it.date or '—'} — {it.name} ({it.type}) — `{it.id}`")
        if g.total > len(g.items):
            lines.append(f"- … and {g.total - len(g.items)} more")
    if p.sources:
        lines += ["", "## Sources"] + [f"- {s.name} `{s.id}`" + (f" {s.url}" if s.url else "") for s in p.sources]
    return "\n".join(lines) + "\n"


@mcp.resource("pb://entity/{slug}", name="entity", title="PeopleBalkans entity profile", mime_type="text/markdown",
              description="Full profile of an entity by slug as Markdown (data as stored), e.g. pb://entity/person_pavel_katurov")
async def entity_resource(slug: str) -> str:
    try:
        return profile_markdown(await svc.get_profile(slug, "full"))
    except Exception as e:
        raise _fail(e)


# ---------------------------------------------------------------- prompts
@mcp.prompt(name="meeting_dossier", title="Meeting dossier")
def meeting_dossier(person: str, context: str = "") -> str:
    """Prepare a short dossier on a person before a meeting."""
    return (f"Prepare a short dossier before a meeting with \"{person}\"" + (f" (context: {context})" if context else "") + ".\n"
            "1) search(query=<name>, type='entity'): find the id; ask me if it is ambiguous.\n"
            "2) get_profile(id, detail='full'): roles, employers, talks, participation, timeline.\n"
            "3) For the 2-3 most recent talks: get_talk(id, transcript_blocks=3): what they talked about, quotes.\n"
            "4) connections(id, 'person_pavel_katurov'): common ground.\n"
            "Answer: 5-8 bullet points, each citing an id; end with 3 conversation topics. Do not include contact details. "
            "Write the answer in the language I use in this conversation.")


@mcp.prompt(name="events_digest", title="Events digest")
def events_digest(city: str = "", date_from: str = "", date_to: str = "", topic: str = "") -> str:
    """Digest of events for a period (optionally by city/topic)."""
    f = ", ".join(x for x in [f"city='{city}'" if city else "", f"date_from='{date_from}'" if date_from else "",
                              f"date_to='{date_to}'" if date_to else "", f"topic='{topic}'" if topic else ""] if x)
    return (f"Make an events digest: call find_events({f}{', ' if f else ''}limit=30).\n"
            "Group by week; for each event give date, title, venue, organizer, key speakers and id.\n"
            "For the 2-3 most significant ones call get_talk(id, transcript_blocks=0) and add one sentence on what it was about. "
            "Do not invent events. Write the digest in the language I use in this conversation.")


@mcp.prompt(name="who_works_on", title="Who works on X in the region")
def who_works_on(topic: str, region: str = "Serbia") -> str:
    """Find people and organizations in the region working on topic X."""
    return (f"Who in the region \"{region}\" works on \"{topic}\"?\n"
            f"1) search(query='{topic}', type='talk', limit=20) and search(query='{topic}', type='entity', limit=20).\n"
            f"2) find_events(topic='{topic}', limit=30): who spoke and who organized.\n"
            "3) For the top 5 people/organizations: get_profile(id): roles and affiliations.\n"
            "Answer: a table \"who | what they do | evidence (event/talk id)\", then 2-3 conclusions. "
            "Write the answer in the language I use in this conversation.")


# ---------------------------------------------------------------- http routes
_health_cache: dict = {"t": 0.0, "v": None}


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request):
    if time.time() - _health_cache["t"] > 15 or _health_cache["v"] is None:
        h = await svc.health()
        h.update({"version": __version__, "service": "peoplebalkans-mcp", "transport": "streamable-http"})
        _health_cache.update(t=time.time(), v=h)
    h = dict(_health_cache["v"])
    prefix = request.headers.get("x-forwarded-prefix", "")
    h["mcp_path"] = f"{prefix}/mcp"
    h["auth"] = {"type": "bearer+oauth2.1" if oauth_server else "bearer", "active_tokens": token_store.count,
                 "oauth_issuer": oauth_server.issuer if oauth_server else None,
                 "rate_limit_per_min": limiter.per_min, "ask_rate_limit_per_min": limiter.ask_per_min}
    return JSONResponse(h, status_code=200 if h["status"] in ("ok", "degraded") else 503)


@mcp.custom_route("/", methods=["GET"])
async def root(request: Request):
    prefix = request.headers.get("x-forwarded-prefix", "")
    info = {"service": "PeopleBalkans MCP", "version": __version__, "mcp": f"{prefix}/mcp", "health": f"{prefix}/health",
            "tools": ["search", "get_profile", "find_events", "connections", "get_talk", "ask", "query_sparql"]}
    accept = request.headers.get("accept", "")
    if "text/html" in accept and settings.public_base_url:
        from starlette.responses import HTMLResponse
        from .landing import landing_html
        base = settings.public_base_url if oauth_server and oauth_server.is_public_host(request.headers.get("host", "")) \
            else f"https://{request.headers.get('host', '')}{prefix}"
        r = HTMLResponse(landing_html(base, __version__))
        r.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
        r.headers["X-Frame-Options"] = "DENY"
        return r
    return JSONResponse(info)


async def _warm_catalog():
    try:
        cat = await svc.catalog.get()
        from .catalog import FORBIDDEN_PREDICATES, PRIVATE_T
        await svc.public.ensure(cat, svc.fuseki, FORBIDDEN_PREDICATES, PRIVATE_T)
    except Exception as e:
        log.warning("catalog / public view warm-up failed: %s", type(e).__name__)


class PrefixMiddleware:
    """Honour X-Forwarded-Prefix (/pb): nginx strips it, but accept it if present, and avoid /mcp/ redirects."""

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix.rstrip("/")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan" and not getattr(self, "_warm", None):
            import asyncio
            self._warm = asyncio.get_running_loop().create_task(_warm_catalog())
        if scope["type"] in ("http", "websocket"):
            path = scope.get("path", "")
            hdrs = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            fwd = hdrs.get("x-forwarded-prefix", "").rstrip("/")
            for pre in {p for p in (fwd, self.prefix) if p}:
                if path == pre or path.startswith(pre + "/"):
                    path = path[len(pre):] or "/"
                    break
            if path == "/mcp/":
                path = "/mcp"
            if path != scope.get("path"):
                scope = dict(scope, path=path, raw_path=path.encode())
            if fwd:
                scope = dict(scope, root_path=fwd)
        await self.app(scope, receive, send)


token_store = TokenStore(settings.tokens_file)
limiter = RateLimiter(settings.rate_limit_per_min, settings.ask_rate_limit_per_min)


def _make_oauth():
    if not settings.public_base_url:
        return None
    try:
        from .oauth import OAuthServer
        return OAuthServer(token_store, base_url=settings.public_base_url, db_path=settings.oauth_db)
    except Exception as e:  # never take the Bearer /pb endpoint down because of OAuth storage
        log.error("OAuth disabled: cannot open %s (%s)", settings.oauth_db, type(e).__name__)
        return None


oauth_server = None


def build_app(inner_app=None, oauth=None):
    global oauth_server
    from .oauth import OAuthRouter
    oauth_server = oauth if oauth is not None else _make_oauth()
    app = inner_app if inner_app is not None else mcp.streamable_http_app()
    if oauth_server is not None:
        app = OAuthRouter(app, oauth_server)
    from .oauth_trace import TraceMiddleware
    store = oauth_server.static if oauth_server else token_store
    app = AuthMiddleware(app, store, limiter, oauth_server)
    return PrefixMiddleware(TraceMiddleware(app, secret_check=store.check), settings.forwarded_prefix)


def main():
    import uvicorn
    uvicorn.run(build_app(), host=settings.mcp_host, port=settings.mcp_port, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", log_level="info", lifespan="on")


if __name__ == "__main__":
    main()
