"""Pydantic output models -> MCP outputSchema / structuredContent."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class Ref(BaseModel):
    id: str = Field(description="Short id (entity slug) usable with get_profile / get_talk / connections")
    name: str = Field(description="Name as stored in the graph (original language)")
    type: str = Field(description="Kind: Person, Organization, Event, Talk, Place, Product, ...")
    date: Optional[str] = Field(None, description="Start date YYYY-MM-DD, if known")


class SearchHit(BaseModel):
    id: str = Field(description="Entity/event slug; for text blocks and quotes a CURIE or uuid")
    uuid: str
    kind: str = Field(description="entity | event | talk | block | quote")
    type: str = Field(description="Object type (Person, Organization, Event, Talk, Document block, Quote ...)")
    title: str = Field(description="Title/name as stored in the graph (original language)")
    snippet: str = Field(description="Up to 300 characters of the stored text (original language), personal data masked")
    date: Optional[str] = None
    score: float = Field(description="Final score (reranker if available, otherwise hybrid)")
    reason: str = Field(description="Why it matched: exact name / BM25 words / vector similarity / reranker")
    uri: str = Field(description="IRI in the graph")
    related: list[Ref] = Field(default_factory=list, description="For text blocks/quotes: related talks, events, documents")


class SearchResult(BaseModel):
    query: str
    type: str
    total: int = Field(description="Total hits before pagination")
    offset: int
    results: list[SearchHit]
    reranked: bool
    note: Optional[str] = None


class RelItem(BaseModel):
    id: str
    name: str
    type: str
    date: Optional[str] = None
    role: str = Field(description="Predicate (CURIE) that creates the relation")
    direction: str = Field(description="out: entity -> object; in: object -> entity")


class RelGroup(BaseModel):
    group: str = Field(description="speaking, participation, organizing, organizers, events_here, works, created_by, "
                                   "affiliations, members, sponsorship, sponsors, part_of, sub_events, location, products, "
                                   "manufacturer, topics, mentioned_in, recordings, documents, cited_by, other")
    title: str = Field(description="Human-readable role group title (English)")
    total: int
    items: list[RelItem]


class SourceRef(BaseModel):
    id: str
    name: str
    url: Optional[str] = None
    via: str = Field(description="dcterms:source of the entity or the source of a fact (FactAssertion)")


class TimelineItem(BaseModel):
    date: str
    what: str
    id: str
    group: str


class Profile(BaseModel):
    id: str
    iri: str
    uuid: str
    name: str = Field(description="Preferred name as stored in the graph (original language)")
    also_known_as: list[str] = Field(description="Other names and spellings (Latin/Cyrillic variants) as stored")
    type: str
    types: list[str]
    description: str
    attributes: dict[str, list[str]] = Field(description="Literal properties (CURIE -> values, as stored, original language), technical fields omitted")
    links: list[str] = Field(description="External links: website, LinkedIn, GitHub, videos")
    relations: list[RelGroup] = Field(description="Relations in both directions, grouped by role, newest first")
    timeline: list[TimelineItem] = Field(description="Timeline of dated relations (oldest first)")
    sources: list[SourceRef]
    aliases: list[str] = Field(description="Other IRIs of the same entity (owl:sameAs inside the graph)")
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
    match: str = Field(description="Why the event matched")


class EventsResult(BaseModel):
    total: int
    offset: int
    has_more: bool
    filters: dict[str, str]
    events: list[EventItem]


class PathStep(BaseModel):
    source: Ref
    predicate: str
    direction: str = Field(description="'->' if source --predicate--> target, '<-' if the other way round")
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
    event: list[Ref] = Field(description="Parent event/series")
    sub_talks: list[Ref] = Field(description="Talks inside the event (if this is an event)")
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
    answer: str = Field(description="Answer in the language of the question, with [id] references after each claim")
    claims: list[Claim]
    sources: list[Ref]
    model: str
    dropped_claims: int = Field(description="Number of model claims dropped because they had no valid source")
    language: str = Field("", description="ISO 639-1 code of the answer language (detected from the question or the lang argument); empty = same as the question")


class SparqlResult(BaseModel):
    form: str
    variables: list[str] = Field(default_factory=list)
    rows: list[dict[str, Optional[str]]] = Field(default_factory=list, description="IRIs as CURIEs (pbe:, pb:, schema:), literals as stored with personal data masked")
    boolean: Optional[bool] = None
    turtle: Optional[str] = None
    row_count: int = 0
    truncated: bool = False
    applied_limit: Optional[int] = None
    filtered_private: int = Field(0, description="Rows/triples hidden as private (emails, contacts)")


class Health(BaseModel):
    status: str
    version: str
