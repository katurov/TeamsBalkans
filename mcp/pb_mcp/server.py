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

INSTRUCTIONS = """PeopleBalkans — аналитик технологического сообщества Балкан (Сербия и соседи): люди, организации,
события, доклады, площадки, продукты. Источник истины — граф знаний (Fuseki), поиск — гибридный индекс Weaviate.
Типичный порядок: search -> get_profile / get_talk -> connections; события по фильтрам — find_events;
короткий ответ со ссылками — ask; точные выборки — query_sparql (только чтение).
Всегда ссылайтесь на id из ответов. Контакты (email, телефоны) маскируются."""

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
        return ToolError(f"{e.code}: {e.message}. Подсказка: повторите позже")
    if isinstance(e, InvalidId):
        return ToolError(f"invalid_argument: {e}")
    log.exception("internal error")
    return ToolError(f"internal_error: {type(e).__name__}. Подсказка: повторите запрос или упростите его")


IdArg = Annotated[str, Field(min_length=1, max_length=300,
                             description="slug (person_pavel_katurov), CURIE (pbe:person_pavel_katurov), полный IRI "
                                         "(https://teamsbalkans.teamof.top/entity/...) или uuid; точное имя тоже принимается")]
DateArg = Annotated[Optional[str], Field(None, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$", description="YYYY-MM-DD (или YYYY, YYYY-MM), напр. 2026-01-01")]


@mcp.tool(annotations=RO, title="Гибридный поиск")
async def search(
    query: Annotated[str, Field(min_length=1, max_length=500, description="Имя, тема или вопрос, напр. 'Павел Катуров', 'взлом прошивок', 'GITEX AI Belgrade'")],
    type: Annotated[Literal["all", "entity", "event", "talk", "block", "quote"], Field(description="Что искать: all | entity (люди, организации, места, продукты) | event | talk | block (фрагменты текстов/стенограмм) | quote")] = "all",
    city: Annotated[Optional[str], Field(None, max_length=100, description="Фильтр по городу (Belgrade/Beograd/Белград, Novi Sad, Online...)")] = None,
    date_from: DateArg = None,
    date_to: DateArg = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Сколько результатов вернуть (1–50)")] = 10,
    alpha: Annotated[float, Field(ge=0.0, le=1.0, description="Баланс гибрида: 0 = только BM25, 1 = только вектор")] = 0.5,
    offset: Annotated[int, Field(ge=0, le=500, description="Смещение для пагинации")] = 0,
) -> M.SearchResult:
    """Гибридный поиск (BM25 + вектор + reranker) по сущностям, событиям, докладам, текстам и цитатам.
    Точное совпадение имени/алиаса всегда первым. Для каждого результата — причина совпадения.
    Дальше: id -> get_profile (люди/организации/места) или get_talk (доклады/события)."""
    try:
        return await svc.search(query, type, city, date_from, date_to, limit, alpha, offset)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Досье сущности")
async def get_profile(
    id: IdArg,
    detail: Annotated[Literal["short", "full"], Field(description="short — кратко (до 8 связей в группе); full — все связи, хронология, все источники")] = "short",
) -> M.Profile:
    """Досье человека, организации, места, продукта или события: имена и алиасы, роли, связи в обе стороны
    (выступления, участие, организация, сотрудники, события на площадке...), хронология и источники (dcterms:source).
    Используйте после search; для доклада с текстом и цитатами — get_talk."""
    try:
        return await svc.get_profile(id, detail)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Поиск событий")
async def find_events(
    topic: Annotated[Optional[str], Field(None, max_length=200, description="Тема, напр. 'AI agents', 'reverse engineering', 'взлом прошивок'")] = None,
    city: Annotated[Optional[str], Field(None, max_length=100, description="Город: Belgrade, Novi Sad, Niš, Online ...")] = None,
    organizer: Annotated[Optional[str], Field(None, max_length=200, description="Организатор, площадка или серия: id (org_startit) или имя ('Startit AI Hub')")] = None,
    date_from: DateArg = None,
    date_to: DateArg = None,
    limit: Annotated[int, Field(ge=1, le=100, description="Размер страницы")] = 20,
    offset: Annotated[int, Field(ge=0, description="Смещение для пагинации")] = 0,
    include_talks: Annotated[bool, Field(description="Включать отдельные доклады (Talk), а не только события")] = True,
    sort: Annotated[Literal["date_desc", "date_asc", "relevance"], Field(description="Сортировка: date_desc (сначала новые), date_asc, relevance")] = "date_desc",
) -> M.EventsResult:
    """События и доклады по теме, городу, организатору/площадке/серии и датам — без SPARQL.
    Возвращает даты, место, организаторов, спикеров и родительское событие. Детали — get_talk(id)."""
    try:
        return await svc.find_events(topic, city, organizer, date_from, date_to, limit, offset, include_talks, sort)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Связи между сущностями")
async def connections(
    a: IdArg,
    b: IdArg,
    max_hops: Annotated[int, Field(ge=1, le=5, description="Максимальная длина пути (1–5)")] = 3,
    max_paths: Annotated[int, Field(ge=1, le=10, description="Сколько кратчайших путей вернуть")] = 3,
) -> M.ConnectionsResult:
    """Кратчайшие пути в графе между двумя сущностями (люди, организации, события, площадки), с предикатами
    и направлением каждого шага. Пример: connections('person_pavel_katurov', 'org_startit')."""
    try:
        return await svc.connections(a, b, max_hops, max_paths)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="Доклад / событие подробно")
async def get_talk(
    id: IdArg,
    transcript_offset: Annotated[int, Field(ge=0, description="С какого блока текста/стенограммы начинать")] = 0,
    transcript_blocks: Annotated[int, Field(ge=0, le=100, description="Сколько блоков текста вернуть (0 — без текста)")] = 20,
) -> M.Talk:
    """Доклад или событие: докладчики и модераторы, родительское событие, место, организаторы, видео и документы,
    текст/стенограмма (постранично) и цитаты. id — из search(type='talk'), find_events или get_profile."""
    try:
        return await svc.get_talk(id, transcript_offset, transcript_blocks)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False), title="Вопрос аналитику")
async def ask(
    question: Annotated[str, Field(min_length=3, max_length=1000, description="Вопрос на естественном языке, напр. 'Кто выступал на Startit AI Hub в ноябре 2026?'")],
    max_sources: Annotated[int, Field(ge=3, le=12, description="Сколько источников из поиска дать модели")] = 8,
) -> M.AskResult:
    """Короткий ответ на вопрос через LLM (OpenRouter через Weaviate generative-openai), строго по найденным
    в графе источникам: каждое утверждение со ссылкой на id сущности/источника. При недоступности LLM — ошибка llm_unavailable."""
    try:
        return await svc.ask(question, max_sources)
    except Exception as e:
        raise _fail(e)


@mcp.tool(annotations=RO, title="SPARQL (только чтение)")
async def query_sparql(
    query: Annotated[str, Field(min_length=5, max_length=20000, description="SELECT / ASK / CONSTRUCT / DESCRIBE. Префиксы pbe: (сущности), pb: (онтология), schema:, dcterms:, rdfs:, owl: подставляются сами. Пример: SELECT ?t ?n WHERE { ?t a pb:Talk ; schema:name ?n } LIMIT 5")],
    limit: Annotated[int, Field(ge=1, le=1000, description="LIMIT по умолчанию/максимум для запроса")] = 100,
) -> M.SparqlResult:
    """Точный read-only SPARQL по графу PeopleBalkans. UPDATE, SERVICE, FROM, LOAD запрещены; LIMIT подставляется,
    таймаут 10 с. IRI сокращаются до CURIE, контакты маскируются, приватные ресурсы (письма) скрыты."""
    try:
        return await svc.query_sparql(query, limit)
    except Exception as e:
        raise _fail(e)


# ---------------------------------------------------------------- resources
def profile_markdown(p: M.Profile) -> str:
    lines = [f"# {p.name}", f"`{p.id}` · {p.type} · {p.iri}", ""]
    if p.also_known_as:
        lines.append("Также: " + "; ".join(p.also_known_as))
    if p.description:
        lines += ["", p.description]
    for k, v in p.attributes.items():
        lines.append(f"- **{k}**: {'; '.join(v)}")
    if p.links:
        lines.append("- **ссылки**: " + " ".join(p.links))
    for g in p.relations:
        lines += ["", f"## {g.title} ({g.total})"]
        for it in g.items:
            lines.append(f"- {it.date or '—'} — {it.name} ({it.type}) — `{it.id}`")
        if g.total > len(g.items):
            lines.append(f"- … и ещё {g.total - len(g.items)}")
    if p.sources:
        lines += ["", "## Источники"] + [f"- {s.name} `{s.id}`" + (f" {s.url}" if s.url else "") for s in p.sources]
    return "\n".join(lines) + "\n"


@mcp.resource("pb://entity/{slug}", name="entity", title="Досье сущности PeopleBalkans", mime_type="text/markdown",
              description="Полное досье сущности по slug, напр. pb://entity/person_pavel_katurov")
async def entity_resource(slug: str) -> str:
    try:
        return profile_markdown(await svc.get_profile(slug, "full"))
    except Exception as e:
        raise _fail(e)


# ---------------------------------------------------------------- prompts
@mcp.prompt(name="meeting_dossier", title="Досье перед встречей")
def meeting_dossier(person: str, context: str = "") -> str:
    """Подготовить досье на человека перед встречей."""
    return (f"Подготовь краткое досье перед встречей с «{person}»" + (f" (контекст: {context})" if context else "") + ".\n"
            "1) search(query=имя, type='entity') — найди id; при неоднозначности уточни.\n"
            "2) get_profile(id, detail='full') — роли, места работы, выступления, участие, хронология.\n"
            "3) Для 2–3 последних выступлений — get_talk(id, transcript_blocks=3): о чём говорил, цитаты.\n"
            "4) connections(id, 'person_pavel_katurov') — общие точки.\n"
            "Ответ: 5–8 пунктов, каждый со ссылкой на id; в конце — 3 темы для разговора. Контакты не приводи.")


@mcp.prompt(name="events_digest", title="Дайджест событий")
def events_digest(city: str = "", date_from: str = "", date_to: str = "", topic: str = "") -> str:
    """Дайджест событий за период (по городу/теме)."""
    f = ", ".join(x for x in [f"city='{city}'" if city else "", f"date_from='{date_from}'" if date_from else "",
                              f"date_to='{date_to}'" if date_to else "", f"topic='{topic}'" if topic else ""] if x)
    return (f"Сделай дайджест событий: вызови find_events({f}{', ' if f else ''}limit=30).\n"
            "Сгруппируй по неделям, для каждого события: дата, название, площадка, организатор, ключевые спикеры, id.\n"
            "Для 2–3 самых значимых — get_talk(id, transcript_blocks=0) и одна фраза о сути. Не выдумывай события.")


@mcp.prompt(name="who_works_on", title="Кто в регионе занимается X")
def who_works_on(topic: str, region: str = "Сербия") -> str:
    """Найти людей и организации региона, которые занимаются темой X."""
    return (f"Кто в регионе «{region}» занимается темой «{topic}»?\n"
            f"1) search(query='{topic}', type='talk', limit=20) и search(query='{topic}', type='entity', limit=20).\n"
            f"2) find_events(topic='{topic}', limit=30) — кто выступал и организовывал.\n"
            "3) Для топ-5 людей/организаций — get_profile(id): роли и аффилиации.\n"
            "Ответ: таблица «кто — чем занимается — подтверждение (id события/доклада)», затем 2–3 вывода.")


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
        await svc.catalog.get()
    except Exception as e:
        log.warning("catalog warm-up failed: %s", type(e).__name__)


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
