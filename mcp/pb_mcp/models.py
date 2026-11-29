"""Pydantic output models -> MCP outputSchema / structuredContent."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class Ref(BaseModel):
    id: str = Field(description="Короткий id (slug сущности), годный для get_profile / get_talk / connections")
    name: str
    type: str = Field(description="Вид: Person, Organization, Event, Talk, Place, Product, ...")
    date: Optional[str] = Field(None, description="Дата начала YYYY-MM-DD, если есть")


class SearchHit(BaseModel):
    id: str = Field(description="slug сущности/события; для блоков и цитат — CURIE или uuid")
    uuid: str
    kind: str = Field(description="entity | event | talk | block | quote")
    type: str = Field(description="Тип объекта (Person, Organization, Event, Talk, Document block, Quote ...)")
    title: str
    snippet: str = Field(description="До 300 символов, ПДн замаскированы")
    date: Optional[str] = None
    score: float = Field(description="Итоговый score (reranker, если доступен, иначе гибридный)")
    reason: str = Field(description="Почему найдено: точное совпадение имени / BM25-слова / векторная близость / reranker")
    uri: str = Field(description="IRI в графе")
    related: list[Ref] = Field(default_factory=list, description="Для блоков/цитат — связанные доклады, события, документы")


class SearchResult(BaseModel):
    query: str
    type: str
    total: int = Field(description="Сколько найдено до пагинации")
    offset: int
    results: list[SearchHit]
    reranked: bool
    note: Optional[str] = None


class RelItem(BaseModel):
    id: str
    name: str
    type: str
    date: Optional[str] = None
    role: str = Field(description="Предикат (CURIE), по которому установлена связь")
    direction: str = Field(description="out — сущность -> объект; in — объект -> сущность")


class RelGroup(BaseModel):
    group: str = Field(description="speaking, participation, organizing, organizers, events_here, works, created_by, "
                                   "affiliations, members, sponsorship, sponsors, part_of, sub_events, location, products, "
                                   "manufacturer, topics, mentioned_in, recordings, documents, cited_by, other")
    title: str
    total: int
    items: list[RelItem]


class SourceRef(BaseModel):
    id: str
    name: str
    url: Optional[str] = None
    via: str = Field(description="dcterms:source сущности или источник факта (FactAssertion)")


class TimelineItem(BaseModel):
    date: str
    what: str
    id: str
    group: str


class Profile(BaseModel):
    id: str
    iri: str
    uuid: str
    name: str
    also_known_as: list[str]
    type: str
    types: list[str]
    description: str
    attributes: dict[str, list[str]] = Field(description="Литеральные свойства (CURIE -> значения), без технических полей")
    links: list[str] = Field(description="Внешние ссылки: сайт, LinkedIn, GitHub, видео")
    relations: list[RelGroup] = Field(description="Связи в обе стороны, сгруппированные по ролям, по дате убыв.")
    timeline: list[TimelineItem] = Field(description="Хронология датированных связей (по возрастанию)")
    sources: list[SourceRef]
    aliases: list[str] = Field(description="Другие IRI той же сущности (owl:sameAs внутри графа)")
    resource_uri: str
    detail: str


class EventItem(BaseModel):
    id: str
    name: str
    type: str
    start: Optional[str] = None
    end: Optional[str] = None
    location: Optional[Ref] = None
    city: Optional[str] = None
    organizers: list[Ref] = Field(default_factory=list)
    speakers: list[Ref] = Field(default_factory=list)
    part_of: Optional[Ref] = None
    match: str = Field(description="Почему событие попало в выдачу")


class EventsResult(BaseModel):
    total: int
    offset: int
    has_more: bool
    filters: dict[str, str]
    events: list[EventItem]


class PathStep(BaseModel):
    source: Ref
    predicate: str
    direction: str = Field(description="'->' если source --predicate--> target, '<-' если наоборот")
    target: Ref


class ConnectionPath(BaseModel):
    hops: int
    steps: list[PathStep]
    text: str


class ConnectionsResult(BaseModel):
    a: Ref
    b: Ref
    found: bool
    max_hops: int
    paths: list[ConnectionPath]
    note: Optional[str] = None


class TranscriptBlock(BaseModel):
    source_id: str
    source_name: str
    seq: int
    text: str


class QuoteItem(BaseModel):
    text: str
    source_id: Optional[str] = None
    source_name: Optional[str] = None


class Talk(BaseModel):
    id: str
    iri: str
    name: str
    also_known_as: list[str]
    type: str
    start: Optional[str] = None
    end: Optional[str] = None
    description: str
    language: list[str]
    speakers: list[Ref]
    moderators: list[Ref]
    event: list[Ref] = Field(description="Родительское событие/серия")
    sub_talks: list[Ref] = Field(description="Доклады внутри события (если это событие)")
    location: list[Ref]
    organizers: list[Ref]
    topics: list[Ref]
    videos: list[Ref]
    documents: list[SourceRef]
    links: list[str]
    transcript: list[TranscriptBlock]
    transcript_total_blocks: int
    transcript_offset: int
    quotes: list[QuoteItem]


class Claim(BaseModel):
    text: str
    sources: list[Ref]


class AskResult(BaseModel):
    question: str
    answer: str = Field(description="Ответ со ссылками [id] после каждого утверждения")
    claims: list[Claim]
    sources: list[Ref]
    model: str
    dropped_claims: int = Field(description="Сколько утверждений модели отброшено из-за отсутствия валидного источника")


class SparqlResult(BaseModel):
    form: str
    variables: list[str] = Field(default_factory=list)
    rows: list[dict[str, Optional[str]]] = Field(default_factory=list, description="IRI в CURIE (pbe:, pb:, schema:), литералы с маскированием ПДн")
    boolean: Optional[bool] = None
    turtle: Optional[str] = None
    row_count: int = 0
    truncated: bool = False
    applied_limit: Optional[int] = None
    filtered_private: int = Field(0, description="Строк/триплов скрыто как приватные (письма, контакты)")


class Health(BaseModel):
    status: str
    version: str
