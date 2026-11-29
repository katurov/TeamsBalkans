#!/usr/bin/env python3
"""Rebuild PeopleBalkans Weaviate classes from the Fuseki graph.

The graph is the source of truth. Vector classes PB_Entity, PB_EventText,
PB_CanonicalQuote and PB_DocumentBlock are a disposable index.

Default mode is --dry-run (read-only). --apply deletes and recreates the
PB_* classes, then loads new objects. It never writes to Fuseki or Redis.

Document blocks are read from the graph (ont:hasVectorBlock + schema:text).
In --apply a Weaviate backup of the current PB_DocumentBlock objects is
still written to disk, but the new index is built only from the graph.

Usage (local/Ollama index; requires FUSEKI_DATASET_URL, WEAVIATE_URL, OLLAMA_EMBED_URL):
  python3 scripts/rebuild_vectors_legacy_ollama.py              # dry-run
  python3 scripts/rebuild_vectors_legacy_ollama.py --dry-run
  python3 scripts/rebuild_vectors_legacy_ollama.py --apply --model bge-m3:latest

On the Oracle production host the live index is rebuilt by the MCP image, not this script:
  cd /opt/peoplebalkans && docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests

# ---------------------------------------------------------------------------
# Endpoints — set via environment (see .env.example). No built-in host defaults.
# ---------------------------------------------------------------------------

def _env(name: str, default: str | None = None) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    if default is not None:
        return default
    return ""


def _dataset_url() -> str:
    return _env("FUSEKI_DATASET_URL").rstrip("/")


FUSEKI_QUERY_URL = _env("FUSEKI_QUERY_URL") or (
    f"{_dataset_url()}/query" if _dataset_url() else ""
)
WEAVIATE_URL = _env("WEAVIATE_URL")
OLLAMA_EMBED_URL = _env("OLLAMA_EMBED_URL")
DEFAULT_MODEL = _env("OLLAMA_MODEL", "bge-m3:latest")
EXPECTED_DIM = int(_env("OLLAMA_EMBED_DIM", "1024") or "1024")

PROJECT_DIR = Path(_env("PB_PROJECT_DIR") or ".")
DUMP_DIR = Path(_env("PB_DUMP_DIR") or ".")
BASE_ENTITY = "https://teamsbalkans.teamof.top/entity/"
BASE_DOC = "https://teamsbalkans.teamof.top/doc/"
BASE_ONT = "https://teamsbalkans.teamof.top/ontology/"
SCHEMA = "https://schema.org/"
SKOS = "http://www.w3.org/2004/02/skos/core#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"

PB_CLASSES = ("PB_Entity", "PB_EventText", "PB_DocumentBlock", "PB_CanonicalQuote")

LANG_PRIORITY = ("en", "sr-Latn", "sr", "hr", "bs", "bg", "ru", "nl", "")

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", re.I)
PHONE_RE = re.compile(r"\b(?:\+\d{1,3}[\s\-]?)?(?:\(?\d{2,4}\)?[\s\-]?){2,4}\d{2,4}\b")
REMINDER_RE = re.compile(
    r"\b(reminder|напомин|don't forget|do not forget|ne zaborav|podsjetnik|подсетник)\b",
    re.I,
)

PERSON_TYPES = {
    SCHEMA + "Person",
    BASE_ONT + "Person",
}
ORG_TYPES = {
    SCHEMA + "Organization",
    SCHEMA + "EducationalOrganization",
    SCHEMA + "Corporation",
    SCHEMA + "NGO",
    SCHEMA + "GovernmentOrganization",
    SCHEMA + "Airline",
    SCHEMA + "NewsMediaOrganization",
    BASE_ONT + "Organization",
}
PLACE_TYPES = {
    SCHEMA + "Place",
    SCHEMA + "City",
    SCHEMA + "Country",
    SCHEMA + "Hotel",
    SCHEMA + "BarOrPub",
    SCHEMA + "CafeOrCoffeeShop",
    SCHEMA + "VirtualLocation",
    SCHEMA + "Continent",
    SCHEMA + "Park",
    SCHEMA + "MovieTheater",
    BASE_ONT + "Place",
    BASE_ONT + "Venue",
    BASE_ONT + "Stage",
    BASE_ONT + "City",
    BASE_ONT + "Country",
}
PROJECT_TYPES = {BASE_ONT + "HackathonProject", SCHEMA + "Project"}
PRODUCT_TYPES = {BASE_ONT + "Product"}
SERIES_TYPES = {
    SCHEMA + "EventSeries",
    BASE_ONT + "EventSeries",
    SCHEMA + "Series",
    BASE_ONT + "Series",
}
AGENT_TYPES = {BASE_ONT + "AIAgent"}
PLAYLIST_TYPES = {SCHEMA + "ItemList"}
EVENT_TYPES = {
    SCHEMA + "Event",
    SCHEMA + "Hackathon",
    SCHEMA + "BusinessEvent",
    SCHEMA + "ExhibitionEvent",
    BASE_ONT + "Talk",
    BASE_ONT + "Event",
    BASE_ONT + "Workshop",
    BASE_ONT + "Panel",
    BASE_ONT + "Hackathon",
}
VIDEO_TYPES = {SCHEMA + "VideoObject"}
EMAIL_TYPES = {SCHEMA + "EmailMessage"}
SKIP_ENTITY_TYPES = EMAIL_TYPES | {
    BASE_ONT + "CanonicalQuote",
    BASE_ONT + "QuoteOccurrence",
    BASE_ONT + "FactAssertion",
    BASE_ONT + "DocumentDescriptor",
    BASE_ONT + "Sponsorship",
    SCHEMA + "Offer",
    SCHEMA + "Award",
}

# Category priority: first match wins. Events/talks/videos are not entities.
ENTITY_CATEGORY_RULES: List[Tuple[str, set]] = [
    ("Person", PERSON_TYPES),
    ("Organization", ORG_TYPES),
    ("Place", PLACE_TYPES),
    ("Project", PROJECT_TYPES),
    ("Product", PRODUCT_TYPES),
    ("EventSeries", SERIES_TYPES),
    ("AIAgent", AGENT_TYPES),
    ("Playlist", PLAYLIST_TYPES),
]

log = logging.getLogger("rebuild_vectors")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _weaviate_headers(extra: Optional[dict] = None) -> dict:
    headers = {"Accept": "application/json"}
    if extra:
        headers.update(extra)
    key = os.environ.get("WEAVIATE_API_KEY") or os.environ.get("WEAVIATE_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _fuseki_auth() -> Optional[tuple]:
    user = os.environ.get("FUSEKI_USER", "").strip()
    password = os.environ.get("FUSEKI_PASS", "")
    if user or password:
        return (user, password)
    return None


def _require_endpoints() -> None:
    missing = [n for n, v in (
        ("FUSEKI_QUERY_URL or FUSEKI_DATASET_URL", FUSEKI_QUERY_URL),
        ("WEAVIATE_URL", WEAVIATE_URL),
        ("OLLAMA_EMBED_URL", OLLAMA_EMBED_URL),
    ) if not v]
    if missing:
        raise SystemExit(
            "Missing required environment variables: "
            + ", ".join(missing)
            + ". See .env.example."
        )


_SPARQL_STORE = None  # pyoxigraph Store if --from-nt
_SPARQL_URL = FUSEKI_QUERY_URL


def configure_sparql(url: Optional[str] = None, nt_path: Optional[Path] = None) -> None:
    """Switch SPARQL source to a URL or a local N-Triples file (pyoxigraph)."""
    global _SPARQL_STORE, _SPARQL_URL
    if url:
        _SPARQL_URL = url
    if nt_path:
        import pyoxigraph as ox
        store = ox.Store()
        store.bulk_load(path=str(nt_path), format=ox.RdfFormat.N_TRIPLES)
        _SPARQL_STORE = store
        log.info("SPARQL source: local NT %s (%s triples)", nt_path, len(store))


def _ox_term(term: Any) -> dict:
    typ = type(term).__name__
    if typ == "NamedNode":
        return {"type": "uri", "value": term.value}
    if typ == "BlankNode":
        return {"type": "bnode", "value": term.value}
    cell = {"type": "literal", "value": term.value}
    lang = getattr(term, "language", None)
    dt = getattr(term, "datatype", None)
    if lang:
        cell["xml:lang"] = lang
    elif dt is not None and getattr(dt, "value", "") not in (
        "", "http://www.w3.org/2001/XMLSchema#string",
    ):
        cell["datatype"] = dt.value
    return cell


def fuseki_select(query: str, timeout: int = 120) -> List[Dict[str, Any]]:
    """SPARQL SELECT. Returns a list of {var: {value, type, xml:lang}}."""
    if _SPARQL_STORE is not None:
        result = _SPARQL_STORE.query(query)
        names = [v.value for v in result.variables]
        bindings = []
        for sol in result:
            row = {}
            for name in names:
                term = sol[name]
                if term is not None:
                    row[name] = _ox_term(term)
            bindings.append(row)
        return bindings
    r = requests.post(
        _SPARQL_URL,
        data=query.encode("utf-8"),
        headers={
            "Content-Type": "application/sparql-query; charset=utf-8",
            "Accept": "application/sparql-results+json",
        },
        auth=_fuseki_auth(),
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json().get("results", {}).get("bindings", [])


def cell(row: dict, key: str, default: str = "") -> str:
    val = row.get(key) or {}
    return val.get("value", default) if isinstance(val, dict) else default


def cell_lang(row: dict, key: str) -> str:
    val = row.get(key) or {}
    return val.get("xml:lang", "") if isinstance(val, dict) else ""


def weaviate_get(path: str, timeout: int = 30, params: Optional[dict] = None) -> Any:
    r = requests.get(
        WEAVIATE_URL.rstrip("/") + path,
        headers=_weaviate_headers(),
        params=params,
        timeout=timeout,
    )
    r.raise_for_status()
    if r.content:
        return r.json()
    return None


def weaviate_graphql(query: str, timeout: int = 60) -> dict:
    r = requests.post(
        WEAVIATE_URL.rstrip("/") + "/v1/graphql",
        headers=_weaviate_headers({"Content-Type": "application/json"}),
        json={"query": query},
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


def weaviate_count(cls: str) -> int:
    data = weaviate_graphql(
        "{ Aggregate { %s { meta { count } } } }" % cls
    )
    rows = (data.get("data") or {}).get("Aggregate", {}).get(cls) or []
    if not rows:
        return 0
    return int(rows[0].get("meta", {}).get("count") or 0)


def ollama_embed(texts: Sequence[str], model: str, batch_size: int = 20) -> List[List[float]]:
    vectors: List[List[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = [t.strip() if (t and t.strip()) else "empty" for t in texts[i:i + batch_size]]
        r = requests.post(
            OLLAMA_EMBED_URL,
            json={"model": model, "input": batch},
            timeout=180,
        )
        r.raise_for_status()
        embs = r.json().get("embeddings") or []
        if len(embs) != len(batch):
            raise RuntimeError(f"Ollama returned {len(embs)} embeddings for {len(batch)} texts")
        vectors.extend(embs)
    return vectors


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def strip_pii(text: str) -> str:
    if not text:
        return ""
    text = EMAIL_RE.sub("[email redacted]", text)
    return text.strip()


def is_email_iri(iri: str) -> bool:
    low = iri.lower()
    return "/entity/email_" in low or "/email/" in low or low.endswith("/email")


def lang_rank(lang: str) -> int:
    lang = lang or ""
    try:
        return LANG_PRIORITY.index(lang)
    except ValueError:
        return len(LANG_PRIORITY)


def pick_literal(values: Sequence[Tuple[str, str]]) -> str:
    """Pick one literal: prefer non-reminder, then language, then longest."""
    cleaned = []
    for text, lang in values:
        t = strip_pii((text or "").strip())
        if t:
            cleaned.append((t, lang or ""))
    if not cleaned:
        return ""
    # drop exact duplicates, keep first lang seen
    uniq = []
    seen = set()
    for t, lang in cleaned:
        key = re.sub(r"\s+", " ", t).lower()
        if key in seen:
            continue
        seen.add(key)
        uniq.append((t, lang))
    non_rem = [x for x in uniq if not REMINDER_RE.search(x[0])]
    pool = non_rem or uniq
    pool.sort(key=lambda x: (lang_rank(x[1]), -len(x[0])))
    return pool[0][0]



def pick_place_name(values: Sequence[Tuple[str, str]]) -> str:
    """One name per place node. Collapses the many 'Online / …' aliases to Online."""
    texts = unique_texts(values)
    if not texts:
        return ""
    lower = [t.lower() for t in texts]
    if any(t == "online" for t in lower):
        return "Online"
    if texts and all(t.lower().startswith("online") for t in texts):
        for t in texts:
            if "virtual" in t.lower():
                return "Online"
        return "Online"
    return pick_literal(values)


def unique_texts(values: Sequence[Tuple[str, str]]) -> List[str]:
    out, seen = [], set()
    for text, _lang in values:
        t = strip_pii((text or "").strip())
        key = re.sub(r"\s+", " ", t).lower()
        if t and key not in seen:
            seen.add(key)
            out.append(t)
    return out


def object_uuid(iri: str, stored: Optional[str] = None) -> str:
    """Prefer pb:uuid when present, otherwise uuid5(NAMESPACE_URL, iri)."""
    if stored:
        raw = stored.lower().replace("urn:uuid:", "").strip()
        try:
            return str(uuid.UUID(raw))
        except ValueError:
            pass
    return str(uuid.uuid5(uuid.NAMESPACE_URL, iri))


def looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(value.replace("urn:uuid:", ""))
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Graph collectors
# ---------------------------------------------------------------------------

def _index_literals(query: str, iri_var: str = "s", text_var: str = "v") -> Dict[str, List[Tuple[str, str]]]:
    out: Dict[str, List[Tuple[str, str]]] = defaultdict(list)
    for row in fuseki_select(query):
        iri = cell(row, iri_var)
        val = cell(row, text_var)
        if iri and val:
            out[iri].append((val, cell_lang(row, text_var)))
    return out


def _index_links(query: str, iri_var: str = "s", val_var: str = "v") -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = defaultdict(list)
    for row in fuseki_select(query):
        iri = cell(row, iri_var)
        val = cell(row, val_var)
        if iri and val and val not in out[iri]:
            out[iri].append(val)
    return out


def load_graph_facts() -> Dict[str, Any]:
    """Read types, names, descriptions and relations for indexable entities."""
    log.info("Reading types and properties from Fuseki…")
    types: Dict[str, set] = defaultdict(set)
    uuids: Dict[str, str] = {}
    q = f"""
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?type ?uuid WHERE {{
      ?s a ?type .
      FILTER(STRSTARTS(STR(?s), "{BASE_ENTITY}") || STRSTARTS(STR(?s), "{BASE_DOC}"))
      OPTIONAL {{ ?s pb:uuid ?uuid }}
    }}
    """
    for row in fuseki_select(q):
        iri = cell(row, "s")
        typ = cell(row, "type")
        if iri and typ:
            types[iri].add(typ)
        uid = cell(row, "uuid")
        if iri and uid:
            uuids[iri] = uid

    names = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:name ?v .
      FILTER(STRSTARTS(STR(?s), "{BASE_ENTITY}") || STRSTARTS(STR(?s), "{BASE_DOC}"))
    }}
    """)
    alts = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX skos: <{SKOS}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:alternateName ?v }} UNION {{ ?s skos:altLabel ?v }}
      FILTER(STRSTARTS(STR(?s), "{BASE_ENTITY}"))
    }}
    """)
    descs = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:description ?v .
      FILTER(STRSTARTS(STR(?s), "{BASE_ENTITY}") || STRSTARTS(STR(?s), "{BASE_DOC}"))
    }}
    """)
    jobs = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s a schema:Person ; schema:jobTitle ?v .
    }}
    """)
    orgs = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:worksFor|schema:affiliation ?org .
      ?org schema:name ?v .
    }}
    """)
    cities = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:address/schema:addressLocality ?v .
    }}
    """)
    streets = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:address/schema:streetAddress ?v .
    }}
    """)
    start_dates = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{ ?s schema:startDate ?v }}
    """)
    end_dates = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{ ?s schema:endDate ?v }}
    """)
    add_types = _index_literals(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:additionalType ?v }} UNION {{ ?s pb:sessionType ?v }}
    }}
    """)
    location_rows = fuseki_select(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?loc ?v WHERE {{
      ?s schema:location ?loc .
      OPTIONAL {{ ?loc schema:name ?v }}
      OPTIONAL {{ FILTER(isLiteral(?loc)) BIND(STR(?loc) AS ?v) }}
    }}
    """)
    locations_by_iri: Dict[str, Dict[str, List[Tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
    for row in location_rows:
        iri = cell(row, "s")
        loc = cell(row, "loc")
        val = cell(row, "v")
        if iri and val:
            locations_by_iri[iri][loc or val].append((val, cell_lang(row, "v")))
    locations: Dict[str, List[str]] = {}
    for iri, per_loc in locations_by_iri.items():
        picked = []
        for _loc_iri, vals in per_loc.items():
            name = pick_place_name(vals)
            if name and name not in picked:
                picked.append(name)
        locations[iri] = picked
    organizers = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s schema:organizer ?org .
      ?org schema:name ?v .
    }}
    """)
    speakers = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:performer ?p }} UNION {{ ?s pb:speaker ?p }} UNION {{ ?s schema:author ?p }}
      ?p schema:name ?v .
    }}
    """)
    parent_events = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:superEvent ?e }} UNION {{ ?s schema:isPartOf ?e }} UNION {{ ?s pb:presentedAt ?e }} UNION {{ ?s pb:submittedTo ?e }}
      ?e schema:name ?v .
    }}
    """)
    parent_iris = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:superEvent ?v }} UNION {{ ?s schema:isPartOf ?v }} UNION {{ ?s pb:presentedAt ?v }}
      FILTER(isIRI(?v))
    }}
    """)
    child_talks = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    PREFIX pb: <{BASE_ONT}>
    SELECT ?s ?v WHERE {{
      {{ ?t schema:superEvent ?s }} UNION {{ ?t schema:isPartOf ?s }} UNION {{ ?t pb:presentedAt ?s }} UNION {{ ?s schema:subEvent ?t }}
      ?t a pb:Talk .
      ?t schema:name ?v .
    }}
    """)
    recorded_at = _index_links(f"""
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      {{ ?s schema:recordedAt ?v }} UNION {{ ?e schema:video ?s . BIND(?e AS ?v) }}
      FILTER(isIRI(?v))
    }}
    """)
    file_uris = _index_links(f"""
    PREFIX pb: <{BASE_ONT}>
    PREFIX schema: <{SCHEMA}>
    SELECT ?s ?v WHERE {{
      ?s pb:fileUri ?v .
      FILTER NOT EXISTS {{ ?s a schema:EmailMessage }}
    }}
    """)

    quotes = []
    for row in fuseki_select(f"""
    PREFIX ont: <{BASE_ONT}>
    SELECT ?q ?text ?sha ?deleted ?uuid WHERE {{
      ?q a ont:CanonicalQuote ;
         ont:canonicalText ?text .
      OPTIONAL {{ ?q ont:textSha256 ?sha }}
      OPTIONAL {{ ?q ont:isDeleted ?deleted }}
      OPTIONAL {{ ?q ont:uuid ?uuid }}
    }}
    """):
        iri = cell(row, "q")
        text = strip_pii(cell(row, "text"))
        if not iri or not text:
            continue
        sha = cell(row, "sha") or hashlib.sha256(text.encode("utf-8")).hexdigest()
        deleted = cell(row, "deleted").lower() in {"true", "1"}
        quotes.append({
            "iri": iri,
            "text": text,
            "sha": sha,
            "deleted": deleted,
            "uuid": object_uuid(iri, cell(row, "uuid")),
        })

    return {
        "types": types,
        "uuids": uuids,
        "names": names,
        "alts": alts,
        "descs": descs,
        "jobs": jobs,
        "orgs": orgs,
        "cities": cities,
        "streets": streets,
        "start_dates": start_dates,
        "end_dates": end_dates,
        "add_types": add_types,
        "locations": locations,
        "organizers": organizers,
        "speakers": speakers,
        "parent_events": parent_events,
        "parent_iris": parent_iris,
        "child_talks": child_talks,
        "recorded_at": recorded_at,
        "file_uris": file_uris,
        "quotes": quotes,
    }


def classify_iri(types: set) -> Optional[str]:
    if types & EMAIL_TYPES:
        return None
    for cat, type_set in ENTITY_CATEGORY_RULES:
        if types & type_set:
            return cat
    return None


def is_event_like(types: set, include_videos: bool) -> bool:
    if types & EMAIL_TYPES:
        return False
    if types & EVENT_TYPES:
        return True
    if include_videos and types & VIDEO_TYPES:
        return True
    return False


def short_type_label(types: set, add_types: Sequence[str], default: str) -> str:
    if types & {BASE_ONT + "Talk"}:
        return "Talk"
    if types & {SCHEMA + "Hackathon", BASE_ONT + "Hackathon"}:
        return "Hackathon"
    if types & {BASE_ONT + "Workshop"}:
        return "Workshop"
    if types & {BASE_ONT + "Panel"}:
        return "Panel"
    if types & {BASE_ONT + "Stage"} and not (types & {BASE_ONT + "Talk"}):
        return "Stage"
    if types & VIDEO_TYPES and not (types & EVENT_TYPES):
        return "Video"
    if types & SERIES_TYPES and not (types & {SCHEMA + "Event", BASE_ONT + "Talk"}):
        return "EventSeries"
    if add_types:
        # Prefer a Latin / English additionalType if present
        picked = pick_literal([(t, "") for t in add_types])
        if picked:
            return picked[:80]
    return default


def build_entities(facts: dict) -> List[dict]:
    objects = []
    skipped_email = 0
    skipped_no_name = 0
    for iri, types in facts["types"].items():
        if is_email_iri(iri) or types & EMAIL_TYPES:
            skipped_email += 1
            continue
        # Events, talks and standalone videos go to PB_EventText, not PB_Entity,
        # except a series that is not itself a dated event/talk.
        if is_event_like(types, include_videos=True) and not (
            (types & SERIES_TYPES) and not (types & {SCHEMA + "Event", BASE_ONT + "Talk", SCHEMA + "Hackathon"})
        ):
            if classify_iri(types) is None:
                continue
            # If it is primarily an event/talk/video, skip entity class (UUID is global).
            if types & (EVENT_TYPES | VIDEO_TYPES) and not (types & (PERSON_TYPES | ORG_TYPES | PLACE_TYPES | PROJECT_TYPES | PRODUCT_TYPES | AGENT_TYPES | PLAYLIST_TYPES)):
                continue
            if types & (EVENT_TYPES | VIDEO_TYPES):
                continue
        category = classify_iri(types)
        if not category:
            continue
        name = pick_literal(facts["names"].get(iri, []))
        if not name:
            skipped_no_name += 1
            continue
        synonyms = unique_texts(facts["alts"].get(iri, []) + facts["names"].get(iri, []))
        synonyms = [s for s in synonyms if s != name][:20]
        job = pick_literal(facts["jobs"].get(iri, []))
        org_names = unique_texts([(o, "") for o in facts["orgs"].get(iri, [])])
        city = pick_literal(facts["cities"].get(iri, []))
        street = pick_literal(facts["streets"].get(iri, []))
        desc = pick_literal(facts["descs"].get(iri, []))
        extra_descs = [d for d in unique_texts(facts["descs"].get(iri, [])) if d != desc]

        parts = []
        if category == "Person":
            if job:
                parts.append(f"Role: {job}")
            if org_names:
                parts.append("Affiliated with: " + ", ".join(org_names))
        elif category == "Place":
            locbits = ", ".join(x for x in (city, street) if x)
            if locbits:
                parts.append(f"Location in {locbits}")
        if desc:
            parts.append(desc)
        elif extra_descs:
            parts.append(extra_descs[0])
        description = strip_pii(". ".join(parts).strip())
        if not description:
            description = ""

        embed_bits = [f"{category}: {name}"]
        if synonyms:
            embed_bits.append("Also known as: " + ", ".join(synonyms[:8]))
        if description:
            embed_bits.append(description)
        elif not description:
            description = f"{category}: {name}"
        for d in extra_descs[:2]:
            if d not in description:
                embed_bits.append(d)
        embed_text = strip_pii(". ".join(embed_bits))

        objects.append({
            "class": "PB_Entity",
            "id": object_uuid(iri, facts["uuids"].get(iri)),
            "properties": {
                "fuseki_uri": iri,
                "name": name,
                "category": category,
                "synonyms": synonyms,
                "description": description[:8000],
                "metadata_json": json.dumps({
                    "types": sorted(t.rsplit("/", 1)[-1] for t in types),
                    "jobTitle": job or None,
                    "worksFor": org_names or None,
                    "city": city or None,
                    "street": street or None,
                }, ensure_ascii=False),
            },
            "_embed_text": embed_text,
        })
    log.info("Entities: %s (skipped email-like %s, nameless %s)", len(objects), skipped_email, skipped_no_name)
    return objects


def build_events(facts: dict, include_videos: bool) -> List[dict]:
    objects = []
    for iri, types in facts["types"].items():
        if is_email_iri(iri) or types & EMAIL_TYPES:
            continue
        if not is_event_like(types, include_videos=include_videos):
            # Pure series stay in PB_Entity (global UUID).
            continue
        name = pick_literal(facts["names"].get(iri, []))
        if not name:
            continue
        desc = pick_literal(facts["descs"].get(iri, []))
        extra_descs = [d for d in unique_texts(facts["descs"].get(iri, [])) if d != desc]
        start = pick_literal(facts["start_dates"].get(iri, []))
        end = pick_literal(facts["end_dates"].get(iri, []))
        loc_names = unique_texts([(x, "") for x in facts["locations"].get(iri, [])])
        org_names = unique_texts([(x, "") for x in facts["organizers"].get(iri, [])])
        speaker_names = unique_texts([(x, "") for x in facts["speakers"].get(iri, [])])
        parent_names = unique_texts([(x, "") for x in facts["parent_events"].get(iri, [])])
        talks = unique_texts([(x, "") for x in facts["child_talks"].get(iri, [])])
        ev_type = short_type_label(types, [t for t, _ in facts["add_types"].get(iri, [])], "Event")
        loc = ", ".join(loc_names)

        bits = []
        if ev_type:
            bits.append(ev_type)
        bits.append(name)
        if parent_names:
            bits.append("Part of: " + ", ".join(parent_names))
        if start or end:
            bits.append("Date: " + " – ".join(x for x in (start, end) if x))
        if loc:
            bits.append("Location: " + loc)
        if org_names:
            bits.append("Organizer: " + ", ".join(org_names))
        if speaker_names:
            bits.append("Speakers: " + ", ".join(speaker_names))
        if talks:
            bits.append("Talks: " + "; ".join(talks[:12]))
        if desc:
            bits.append(desc)
        for d in extra_descs[:1]:
            bits.append(d)
        embed_text = strip_pii(". ".join(bits))
        text_chunk = strip_pii(desc or embed_text)[:4000]

        is_talk = ev_type == "Talk" or (types & {BASE_ONT + "Talk"} and not (types & {SCHEMA + "Event"} and ev_type != "Talk"))
        # talk_uri is set when this row is a talk; event_uri prefers parent event if any.
        parent_iri = (facts["parent_iris"].get(iri) or [None])[0]
        if types & {BASE_ONT + "Talk"}:
            talk_uri = iri
            event_uri = parent_iri or iri
        else:
            talk_uri = ""
            event_uri = iri

        objects.append({
            "class": "PB_EventText",
            "id": object_uuid(iri, facts["uuids"].get(iri)),
            "properties": {
                "fuseki_uri": iri,
                "event_uri": event_uri or iri,
                "talk_uri": talk_uri,
                "title": name,
                "text_chunk": text_chunk or name,
                "event_type": ev_type,
                "date": start,
                "location_name": loc,
                "location": loc,
                "speakers": speaker_names,
                "summary": (desc or "")[:2000],
                "metadata_json": json.dumps({
                    "endDate": end or None,
                    "organizers": org_names or None,
                    "talks": talks[:20] or None,
                    "parent": parent_names or None,
                }, ensure_ascii=False),
            },
            "_embed_text": embed_text,
        })
    log.info("Events/talks%s: %s", " + videos" if include_videos else "", len(objects))
    return objects


def build_quotes(facts: dict) -> List[dict]:
    objects = []
    for q in facts["quotes"]:
        objects.append({
            "class": "PB_CanonicalQuote",
            "id": q["uuid"],
            "properties": {
                "canonical_quote_uri": q["iri"],
                "canonical_text": q["text"],
                "text_sha256": q["sha"],
                "is_deleted": bool(q["deleted"]),
            },
            "_embed_text": q["text"],
        })
    log.info("Canonical quotes: %s", len(objects))
    return objects


# ---------------------------------------------------------------------------
# Document blocks from the graph (ont:hasVectorBlock + schema:text)
# ---------------------------------------------------------------------------

def build_document_blocks() -> List[dict]:
    """Index PB_DocumentBlock from graph texts only. Emails are not used."""
    rows = fuseki_select(f"""
    PREFIX ont: <{BASE_ONT}>
    PREFIX schema: <https://schema.org/>
    SELECT ?doc ?block ?seq ?uuid ?uuid2 ?text ?urn ?deleted ?start ?span
    WHERE {{
      ?doc ont:hasVectorBlock ?block .
      ?block ont:sequenceIndex ?seq ;
             schema:text ?text .
      OPTIONAL {{ ?block ont:uuid ?uuid }}
      OPTIONAL {{ ?block ont:startVectorBlockId ?uuid2 }}
      OPTIONAL {{ ?doc ont:canonicalUrn ?urn }}
      OPTIONAL {{ ?block ont:isDeleted ?deleted }}
      OPTIONAL {{ ?block ont:charOffsetStart ?start }}
      OPTIONAL {{ ?block ont:spanLength ?span }}
      FILTER NOT EXISTS {{ ?doc a schema:EmailMessage }}
    }}
    """)
    objects = []
    seen = set()
    for row in rows:
        iri = cell(row, "block")
        doc = cell(row, "doc")
        text = strip_pii(cell(row, "text"))
        if not iri or not doc or not text:
            continue
        if is_email_iri(doc):
            continue
        seq_s = cell(row, "seq") or "0"
        try:
            seq = int(seq_s)
        except ValueError:
            seq = 0
        uid = cell(row, "uuid") or cell(row, "uuid2")
        if not uid and iri.startswith("urn:uuid:"):
            uid = iri[len("urn:uuid:"):]
        if not uid:
            uid = object_uuid(f"{doc}#chunk_{seq}")
        key = (doc, seq, uid)
        if key in seen:
            continue
        seen.add(key)
        urn = cell(row, "urn") or doc
        deleted = cell(row, "deleted").lower() in {"true", "1"}
        start, span = cell(row, "start"), cell(row, "span")
        meta = {}
        if start:
            try:
                meta["range"] = [int(start), int(start) + int(span or 0)]
            except ValueError:
                pass
        lang = cell_lang(row, "text")
        if lang:
            meta["lang"] = lang
        objects.append({
            "class": "PB_DocumentBlock",
            "id": uid,
            "properties": {
                "document_urn": urn,
                "document_uri": doc,
                "content": text,
                "sequence_index": seq,
                "section_metadata": json.dumps(meta, ensure_ascii=False) if meta else "",
                "token_count": int(len(text.split()) * 1.3),
                "is_deleted": deleted,
            },
            "_embed_text": text,
            "_source": "graph",
        })
    log.info("Document blocks from graph: %s", len(objects))
    return objects


# ---------------------------------------------------------------------------
# Document blocks from local files (graph has no safe articleBody)
# ---------------------------------------------------------------------------

def chunk_markdown(content: str, max_chars: int = 1500, min_chars: int = 300) -> List[dict]:
    """Same heading-aware splitter as ingest_and_vectorize.py (UUID-compatible)."""
    lines = content.splitlines(keepends=True)
    chunks = []
    current_lines = []
    current_start = 0
    pos = 0
    current_h1 = ""
    current_h2 = ""
    for line in lines:
        line_start = pos
        pos += len(line)
        h1_m = re.match(r"^#\s+(.+)", line)
        if h1_m:
            current_h1 = h1_m.group(1).strip()
        h2_m = re.match(r"^##\s+(.+)", line)
        if h2_m:
            current_h2 = h2_m.group(1).strip()
        is_heading = bool(re.match(r"^#{1,3}\s+", line))
        current_text = "".join(current_lines)
        if is_heading and len(current_text) >= min_chars:
            chunks.append({
                "start": current_start, "end": line_start,
                "content": current_text.strip(), "h1": current_h1, "h2": current_h2,
            })
            current_lines = [line]
            current_start = line_start
        elif len(current_text) + len(line) > max_chars and line.strip() == "":
            current_lines.append(line)
            chunks.append({
                "start": current_start, "end": pos,
                "content": "".join(current_lines).strip(), "h1": current_h1, "h2": current_h2,
            })
            current_lines = []
            current_start = pos
        else:
            current_lines.append(line)
    if current_lines:
        chunks.append({
            "start": current_start, "end": pos,
            "content": "".join(current_lines).strip(), "h1": current_h1, "h2": current_h2,
        })
    return [c for c in chunks if c["content"]]


def chunk_text(text: str, target_chars: int = 1600, overlap_chars: int = 200) -> List[str]:
    """Window splitter used for YouTube transcripts in ingest_youtube_nstechtalks.py."""
    text = text.strip()
    if not text:
        return []
    chunks = []
    start = 0
    n = len(text)
    while start < n:
        if n - start <= target_chars:
            chunk = text[start:].strip()
            if chunk:
                chunks.append(chunk)
            break
        end = start + target_chars
        window = text[start:end]
        break_pos = window.rfind("\n\n")
        if break_pos < target_chars // 3:
            break_pos = window.rfind(". ")
        if break_pos < target_chars // 3:
            break_pos = len(window)
        else:
            break_pos = start + break_pos + (2 if window[break_pos:break_pos + 2] == "\n\n" else 1)
        chunk = text[start:break_pos].strip()
        if chunk:
            chunks.append(chunk)
        start = max(break_pos - overlap_chars, start + 1)
    return chunks


def _file_from_uri(file_uri: str, project_dir: Path) -> Optional[Path]:
    if file_uri.startswith("file://"):
        path = Path(urlparse(file_uri).path)
    else:
        path = Path(file_uri)
    if path.exists():
        return path
    # Try relocating a historical absolute path under the current project dir.
    parts = path.parts
    if "PeopleBalkans" in parts:
        idx = parts.index("PeopleBalkans")
        cand = project_dir.joinpath(*parts[idx + 1:])
        if cand.exists():
            return cand
    rel = project_dir / path.name
    return rel if rel.exists() else None


def blocks_from_markdown(doc_uri: str, doc_urn: str, path: Path) -> List[dict]:
    content = path.read_text(encoding="utf-8", errors="replace")
    objs = []
    for seq_idx, rc in enumerate(chunk_markdown(content)):
        chunk_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_uri}#chunk_{seq_idx}"))
        words = len(rc["content"].split())
        meta = json.dumps({"h1": rc["h1"], "h2": rc["h2"], "range": [rc["start"], rc["end"]], "source": str(path)}, ensure_ascii=False)
        text = strip_pii(rc["content"])
        if not text:
            continue
        objs.append({
            "class": "PB_DocumentBlock",
            "id": chunk_id,
            "properties": {
                "document_urn": doc_urn or doc_uri,
                "document_uri": doc_uri,
                "content": text,
                "sequence_index": seq_idx,
                "section_metadata": meta,
                "token_count": int(words * 1.3),
                "is_deleted": False,
            },
            "_embed_text": text,
            "_source": "file",
        })
    return objs


def collect_file_blocks(facts: dict, project_dir: Path, docs_dir: Path, youtube_json: Optional[Path]) -> Tuple[List[dict], dict]:
    """Build document blocks from local files referenced by the graph / manifest."""
    report = {
        "manifest_docs": 0,
        "graph_fileuri_docs": 0,
        "youtube_videos": 0,
        "youtube_json_missing": False,
        "missing_files": [],
        "by_uri": {},
    }
    by_uri: Dict[str, List[dict]] = {}

    manifest_path = docs_dir / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for doc in manifest.get("documents") or []:
            doc_uri = doc.get("document_uri") or ""
            doc_urn = doc.get("canonical_urn") or doc_uri
            local = doc.get("local_path") or ""
            path = Path(local) if os.path.isabs(local) else project_dir / local
            if not path.exists():
                alt = docs_dir / Path(local).name
                path = alt if alt.exists() else path
            if not path.exists():
                report["missing_files"].append(str(local))
                continue
            blocks = blocks_from_markdown(doc_uri, doc_urn, path)
            by_uri[doc_uri] = blocks
            report["manifest_docs"] += 1
            report["by_uri"][doc_uri] = len(blocks)

    for iri, uris in facts["file_uris"].items():
        if iri in by_uri:
            continue
        for fu in uris:
            path = _file_from_uri(fu, project_dir)
            if not path:
                report["missing_files"].append(fu)
                continue
            urn = iri
            blocks = blocks_from_markdown(iri, urn, path)
            by_uri[iri] = blocks
            report["graph_fileuri_docs"] += 1
            report["by_uri"][iri] = len(blocks)
            break

    if youtube_json and youtube_json.exists():
        pl = json.loads(youtube_json.read_text(encoding="utf-8"))
        videos = pl if isinstance(pl, list) else (pl.get("videos") or pl.get("items") or [])
        for vid in videos:
            transcript = vid.get("transcript") or ""
            if not transcript:
                continue
            video_id = vid.get("video_id") or vid.get("id") or ""
            doc_uri = vid.get("document_uri") or (f"{BASE_ENTITY}video_{video_id}" if video_id else "")
            if not doc_uri:
                continue
            chunks = chunk_text(strip_pii(transcript), target_chars=1600, overlap_chars=200)
            blocks = []
            for seq_idx, ch in enumerate(chunks):
                chunk_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_uri}#chunk_{seq_idx}"))
                blocks.append({
                    "class": "PB_DocumentBlock",
                    "id": chunk_id,
                    "properties": {
                        "document_urn": f"urn:youtube:{video_id}#chunk={seq_idx}" if video_id else doc_uri,
                        "document_uri": doc_uri,
                        "content": ch,
                        "sequence_index": seq_idx,
                        "section_metadata": json.dumps({"source": "youtube_playlist_videos.json", "video_id": video_id}, ensure_ascii=False),
                        "token_count": int(len(ch.split()) * 1.3),
                        "is_deleted": False,
                    },
                    "_embed_text": ch,
                    "_source": "youtube_json",
                })
            if blocks:
                by_uri[doc_uri] = blocks
                report["youtube_videos"] += 1
                report["by_uri"][doc_uri] = len(blocks)
    else:
        report["youtube_json_missing"] = True

    objects = [o for blocks in by_uri.values() for o in blocks]
    report["file_blocks"] = len(objects)
    report["file_uris"] = len(by_uri)
    log.info(
        "File-based document blocks: %s from %s URIs (manifest=%s, extra fileUri=%s, youtube videos=%s)",
        report["file_blocks"], report["file_uris"],
        report["manifest_docs"], report["graph_fileuri_docs"], report["youtube_videos"],
    )
    return objects, report


def iter_weaviate_blocks(page_size: int = 100) -> Iterable[dict]:
    """Read existing PB_DocumentBlock objects including vectors (read-only)."""
    after = None
    while True:
        cursor = f', after: "{after}"' if after else ""
        q = f"""
        {{
          Get {{
            PB_DocumentBlock(limit: {page_size}{cursor}) {{
              document_urn document_uri content sequence_index section_metadata token_count is_deleted
              _additional {{ id vector }}
            }}
          }}
        }}
        """
        data = weaviate_graphql(q, timeout=120)
        rows = (data.get("data") or {}).get("Get", {}).get("PB_DocumentBlock") or []
        if not rows:
            break
        for row in rows:
            yield row
        after = (rows[-1].get("_additional") or {}).get("id")
        if not after or len(rows) < page_size:
            break


def weaviate_block_inventory() -> dict:
    """Count current blocks by document_uri without fetching full texts."""
    data = weaviate_graphql(
        "{ Aggregate { PB_DocumentBlock(groupBy: [\"document_uri\"]) { groupedBy { value } meta { count } } } }"
    )
    rows = (data.get("data") or {}).get("Aggregate", {}).get("PB_DocumentBlock") or []
    by_uri = {}
    for row in rows:
        uri = (row.get("groupedBy") or {}).get("value") or ""
        by_uri[uri] = int(row.get("meta", {}).get("count") or 0)
    return by_uri


def export_weaviate_blocks(path: Path) -> List[dict]:
    """Write a JSON backup of current document blocks (properties + vectors)."""
    objects = []
    for row in iter_weaviate_blocks():
        add = row.get("_additional") or {}
        props = {k: row.get(k) for k in (
            "document_urn", "document_uri", "content", "sequence_index",
            "section_metadata", "token_count", "is_deleted",
        )}
        objects.append({
            "class": "PB_DocumentBlock",
            "id": add.get("id"),
            "properties": props,
            "vector": add.get("vector"),
            "_source": "weaviate_backup",
        })
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(objects, ensure_ascii=False), encoding="utf-8")
    log.info("Exported %s PB_DocumentBlock objects to %s", len(objects), path)
    return objects


def merge_blocks(file_blocks: List[dict], backup_blocks: List[dict]) -> Tuple[List[dict], dict]:
    """Prefer freshly chunked files; keep Weaviate backup for URIs not rebuilt."""
    have = {b["properties"]["document_uri"] for b in file_blocks}
    kept = []
    skipped_no_vec = 0
    for b in backup_blocks:
        uri = (b.get("properties") or {}).get("document_uri")
        if uri in have:
            continue
        if not b.get("id"):
            continue
        if not b.get("vector"):
            skipped_no_vec += 1
            # Will need re-embed
            text = (b.get("properties") or {}).get("content") or ""
            if not text:
                continue
            b["_embed_text"] = text
        kept.append(b)
    report = {
        "restored_uris": len({(b.get("properties") or {}).get("document_uri") for b in kept}),
        "restored_blocks": len(kept),
        "need_reembed": sum(1 for b in kept if b.get("_embed_text") and not b.get("vector")),
        "skipped_empty": skipped_no_vec,
    }
    return file_blocks + kept, report


# ---------------------------------------------------------------------------
# Schema backup / recreate (apply only)
# ---------------------------------------------------------------------------

SCHEMA_STRIP_KEYS = {
    "shardingConfig", "replicationConfig", "multiTenancyConfig",
}


def sanitize_class_schema(cls_obj: dict) -> dict:
    out = {
        "class": cls_obj["class"],
        "description": cls_obj.get("description") or "",
        "vectorizer": "none",
        "vectorIndexType": cls_obj.get("vectorIndexType") or "hnsw",
        "properties": [],
    }
    vic = dict(cls_obj.get("vectorIndexConfig") or {})
    # Keep distance / HNSW knobs, drop verbose compression defaults if disabled
    keep_vic = {k: vic[k] for k in (
        "distance", "ef", "efConstruction", "maxConnections",
        "dynamicEfMin", "dynamicEfMax", "dynamicEfFactor",
        "vectorCacheMaxObjects", "flatSearchCutoff", "cleanupIntervalSeconds",
        "skip", "filterStrategy",
    ) if k in vic}
    if keep_vic:
        out["vectorIndexConfig"] = keep_vic
    iic = cls_obj.get("invertedIndexConfig") or {}
    if iic.get("bm25"):
        out["invertedIndexConfig"] = {
            "bm25": iic["bm25"],
            "stopwords": iic.get("stopwords") or {"preset": "en"},
        }
    for p in cls_obj.get("properties") or []:
        prop = {
            "name": p["name"],
            "dataType": p["dataType"],
        }
        if p.get("tokenization"):
            prop["tokenization"] = p["tokenization"]
        if "indexFilterable" in p:
            prop["indexFilterable"] = p["indexFilterable"]
        if "indexSearchable" in p:
            prop["indexSearchable"] = p["indexSearchable"]
        out["properties"].append(prop)
    return out


def backup_pb_schema(path: Path) -> List[dict]:
    schema = weaviate_get("/v1/schema")
    classes = [c for c in (schema.get("classes") or []) if c.get("class") in PB_CLASSES]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"classes": classes}, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Wrote schema backup (%s classes) to %s", len(classes), path)
    return classes


def recreate_classes(class_schemas: List[dict], only: Sequence[str]) -> None:
    wanted = set(only)
    by_name = {c["class"]: c for c in class_schemas}
    for name in only:
        raw = by_name.get(name)
        if not raw:
            raise RuntimeError(f"No schema backup for class {name}")
        body = sanitize_class_schema(raw)
        log.info("Deleting Weaviate class %s", name)
        r = requests.delete(
            f"{WEAVIATE_URL.rstrip('/')}/v1/schema/{name}",
            headers=_weaviate_headers(),
            timeout=60,
        )
        if r.status_code not in (200, 204, 404):
            r.raise_for_status()
        log.info("Creating Weaviate class %s (vectorizer=none)", name)
        r = requests.post(
            f"{WEAVIATE_URL.rstrip('/')}/v1/schema",
            headers=_weaviate_headers({"Content-Type": "application/json"}),
            json=body,
            timeout=60,
        )
        r.raise_for_status()


def weaviate_batch_insert(objects: List[dict], batch_size: int = 50) -> int:
    inserted = 0
    endpoint = WEAVIATE_URL.rstrip("/") + "/v1/batch/objects"
    for i in range(0, len(objects), batch_size):
        batch = []
        for obj in objects[i:i + batch_size]:
            item = {
                "class": obj["class"],
                "id": obj["id"],
                "properties": obj["properties"],
            }
            if obj.get("vector"):
                item["vector"] = obj["vector"]
            batch.append(item)
        r = requests.post(
            endpoint,
            headers=_weaviate_headers({"Content-Type": "application/json"}),
            json={"objects": batch},
            timeout=120,
        )
        r.raise_for_status()
        res = r.json()
        # API may return a list or {"results": [...]} depending on version
        items = res if isinstance(res, list) else (res.get("results") or res.get("objects") or [])
        for item in items:
            status = (item.get("result") or {}).get("status") or item.get("status")
            if status in {"SUCCESS", "SUCCESSFUL", None} and not (item.get("result") or {}).get("errors"):
                inserted += 1
            else:
                err = (item.get("result") or {}).get("errors") or item
                log.warning("Weaviate batch error: %s", err)
        log.info("  uploaded %s/%s", min(i + batch_size, len(objects)), len(objects))
    return inserted


def attach_vectors(objects: List[dict], model: str, batch_size: int) -> None:
    need = [o for o in objects if not o.get("vector")]
    if not need:
        log.info("All %s objects already have vectors", len(objects))
        return
    texts = [o.get("_embed_text") or "empty" for o in need]
    log.info("Embedding %s texts with %s (batch %s)…", len(texts), model, batch_size)
    t0 = time.time()
    vecs = ollama_embed(texts, model, batch_size=batch_size)
    if vecs and len(vecs[0]) != EXPECTED_DIM:
        log.warning("Unexpected embedding size %s (expected %s)", len(vecs[0]), EXPECTED_DIM)
    for obj, vec in zip(need, vecs):
        obj["vector"] = vec
    log.info("Embedded %s objects in %.1fs", len(need), time.time() - t0)


# ---------------------------------------------------------------------------
# Health checks (read-only)
# ---------------------------------------------------------------------------

def check_systems(model: str) -> dict:
    info: Dict[str, Any] = {}
    _require_endpoints()

    admin_url = _env("FUSEKI_ADMIN_URL")
    if not admin_url and _dataset_url():
        # dataset URL is typically https://host/PeopleBalkans → try origin/$/server
        from urllib.parse import urlparse as _urlparse
        parsed = _urlparse(_dataset_url())
        admin_url = f"{parsed.scheme}://{parsed.netloc}/$/server"
    fuseki_meta: Dict[str, Any] = {}
    if admin_url:
        try:
            r = requests.get(admin_url, auth=_fuseki_auth(), timeout=10)
            if r.ok:
                fuseki_meta = r.json()
        except Exception as exc:
            log.warning("Fuseki admin check skipped (%s)", exc)
    count_rows = fuseki_select("SELECT (COUNT(*) AS ?c) WHERE { ?s ?p ?o }")
    triples = int(cell(count_rows[0], "c") or 0) if count_rows else 0
    info["fuseki"] = {
        "ok": True,
        "version": fuseki_meta.get("version", "unknown"),
        "url": FUSEKI_QUERY_URL or _SPARQL_URL,
        "triples": triples,
        "auth": "basic" if _fuseki_auth() else "none",
    }

    meta = weaviate_get("/v1/meta")
    ready = requests.get(WEAVIATE_URL.rstrip("/") + "/v1/.well-known/ready", timeout=10)
    counts = {cls: weaviate_count(cls) for cls in PB_CLASSES}
    info["weaviate"] = {
        "ok": ready.status_code == 200,
        "version": meta.get("version"),
        "url": WEAVIATE_URL,
        "auth": "none" if not (os.environ.get("WEAVIATE_API_KEY") or os.environ.get("WEAVIATE_KEY")) else "env-key",
        "vectorizer_modules_present": "not used; PB_* use vectorizer=none",
        "counts": counts,
    }

    ollama_base = OLLAMA_EMBED_URL
    if ollama_base.endswith("/api/embed"):
        ollama_base = ollama_base[: -len("/api/embed")]
    ollama_base = ollama_base.rstrip("/")
    tags = requests.get(ollama_base + "/api/tags", timeout=10)
    tags.raise_for_status()
    models = [m.get("name") for m in (tags.json().get("models") or [])]
    ver = requests.get(ollama_base + "/api/version", timeout=10)
    ollama_ver = ver.json().get("version") if ver.ok else None
    t0 = time.time()
    test_vec = ollama_embed(["PeopleBalkans rebuild dry-run"], model, batch_size=1)[0]
    info["ollama"] = {
        "ok": True,
        "version": ollama_ver,
        "url": OLLAMA_EMBED_URL,
        "models": models,
        "requested_model": model,
        "model_present": model in models or any(m.startswith(model.split(":")[0]) for m in models),
        "test_dim": len(test_vec),
        "test_sec": round(time.time() - t0, 3),
    }
    return info


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def setup_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.handlers.clear()
    log.addHandler(fh)
    log.addHandler(sh)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Rebuild Weaviate PB_* index from the Fuseki graph")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=None,
                      help="Only count and print sample texts (default)")
    mode.add_argument("--apply", action="store_true",
                      help="Delete PB_* classes and reload them (writes to Weaviate only)")
    p.add_argument("--model", default=DEFAULT_MODEL, help="Ollama embedding model")
    p.add_argument("--classes", default=",".join(PB_CLASSES),
                   help="Comma-separated class list")
    p.add_argument("--project-dir", type=Path, default=PROJECT_DIR)
    p.add_argument("--docs-dir", type=Path, default=None)
    p.add_argument("--youtube-json", type=Path, default=None)
    p.add_argument("--log", type=Path, default=DUMP_DIR / "rebuild_vectors.log")
    p.add_argument("--batch-size", type=int, default=20)
    p.add_argument("--no-videos", action="store_true",
                   help="Do not index schema:VideoObject in PB_EventText")
    p.add_argument("--blocks-source", choices=("graph", "files", "weaviate"), default="graph",
                   help="graph (default): only schema:text blocks from the graph; "
                        "files and weaviate are emergency fallbacks")
    p.add_argument("--from-nt", type=Path, default=None,
                   help="Read the graph from a local N-Triples dump via pyoxigraph (dry-run)")
    p.add_argument("--sparql-url", default=None, help="Override Fuseki SPARQL URL")
    p.add_argument("--skip-health", action="store_true",
                   help="Skip live Fuseki/Weaviate/Ollama checks (used with --from-nt)")
    return p.parse_args(argv)


def preview(objects: List[dict], n: int = 3) -> None:
    for obj in objects[:n]:
        props = obj.get("properties") or {}
        label = props.get("name") or props.get("title") or props.get("canonical_quote_uri") or props.get("document_uri") or obj.get("id")
        text = obj.get("_embed_text") or props.get("content") or props.get("canonical_text") or ""
        snippet = re.sub(r"\s+", " ", text)[:400]
        log.info("  • %s [%s] %s", obj.get("class"), obj.get("id"), label)
        log.info("    text: %s", snippet)


def category_counts(objects: List[dict], prop: str) -> Dict[str, int]:
    counts: Dict[str, int] = defaultdict(int)
    for o in objects:
        counts[str((o.get("properties") or {}).get(prop) or "")] += 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    apply = bool(args.apply)
    # default dry-run when neither flag is given
    if args.dry_run is None and not apply:
        apply = False
    setup_logging(args.log)
    classes = [c.strip() for c in args.classes.split(",") if c.strip()]
    unknown = [c for c in classes if c not in PB_CLASSES]
    if unknown:
        log.error("Unknown classes: %s", unknown)
        return 2
    project_dir = args.project_dir
    docs_dir = args.docs_dir or (project_dir / "documents")
    youtube_json = args.youtube_json or (project_dir / "youtube_playlist_videos.json")
    include_videos = not args.no_videos
    if args.sparql_url:
        configure_sparql(url=args.sparql_url)
    if args.from_nt:
        configure_sparql(nt_path=args.from_nt)
        args.skip_health = True

    if not args.skip_health:
        _require_endpoints()
    elif args.sparql_url or FUSEKI_QUERY_URL:
        pass
    log.info("PeopleBalkans vector rebuild  mode=%s  model=%s  classes=%s",
             "APPLY" if apply else "DRY-RUN", args.model, ",".join(classes))
    if apply:
        log.info("APPLY will delete and recreate the selected Weaviate classes. Fuseki and Redis will not be touched.")
        if args.from_nt:
            log.error("--apply cannot use --from-nt; it needs the live Weaviate.")
            return 2

    if args.skip_health:
        info = {"fuseki": {"version": "local-nt" if args.from_nt else "skipped", "triples": "?"},
                "weaviate": {"version": "skipped", "auth": "skipped", "counts": {c: 0 for c in PB_CLASSES}},
                "ollama": {"version": "skipped", "model_present": True, "test_dim": EXPECTED_DIM}}
        log.info("Health checks skipped (--skip-health/--from-nt)")
    else:
        info = check_systems(args.model)
    log.info("Fuseki %s, triples=%s, no auth", info["fuseki"]["version"], info["fuseki"]["triples"])
    log.info("Weaviate %s, current counts=%s, auth=%s",
             info["weaviate"]["version"], info["weaviate"]["counts"], info["weaviate"]["auth"])
    log.info("Ollama %s, model %s present=%s, test dim=%s",
             info["ollama"]["version"], args.model, info["ollama"]["model_present"], info["ollama"]["test_dim"])
    if not info["ollama"]["model_present"]:
        log.error("Requested model is not available in Ollama.")
        return 2
    if info["ollama"]["test_dim"] != EXPECTED_DIM:
        log.warning("Model dimension is %s, historical index used %s", info["ollama"]["test_dim"], EXPECTED_DIM)

    facts = load_graph_facts()
    planned: Dict[str, List[dict]] = {}
    if "PB_Entity" in classes:
        planned["PB_Entity"] = build_entities(facts)
    if "PB_EventText" in classes:
        planned["PB_EventText"] = build_events(facts, include_videos=include_videos)
    if "PB_CanonicalQuote" in classes:
        planned["PB_CanonicalQuote"] = build_quotes(facts)

    file_report = {}
    if "PB_DocumentBlock" in classes:
        if args.blocks_source == "graph":
            planned["PB_DocumentBlock"] = build_document_blocks()
            file_report = {"effective_source": "graph (ont:hasVectorBlock + schema:text)",
                           "graph_blocks": len(planned["PB_DocumentBlock"])}
        elif args.blocks_source == "files":
            file_blocks, file_report = collect_file_blocks(facts, project_dir, docs_dir, youtube_json)
            planned["PB_DocumentBlock"] = file_blocks
            file_report["effective_source"] = "local files only"
        else:
            file_report = {"effective_source": "weaviate backup (filled only at --apply)"}
            planned["PB_DocumentBlock"] = []

    log.info("======= Planned counts vs current Weaviate =======")
    current = info["weaviate"]["counts"]
    for cls in classes:
        objs = planned.get(cls) or []
        expected = len(objs)
        current_n = current.get(cls, 0)
        log.info("  %s: current %s  →  expected %s  (delta %+d)",
                 cls, current_n, expected, expected - (current_n or 0))
    if "PB_Entity" in planned:
        log.info("  PB_Entity categories: %s", category_counts(planned["PB_Entity"], "category"))
    if "PB_EventText" in planned:
        log.info("  PB_EventText types: %s", category_counts(planned["PB_EventText"], "event_type"))
    if file_report:
        log.info("  Document sources: %s", {k: file_report[k] for k in file_report if k != "by_uri"})

    log.info("======= Sample embedding texts (dry-run preview) =======")
    for cls in classes:
        if planned.get(cls):
            preview(planned[cls], 3)
        elif cls == "PB_DocumentBlock":
            log.info("  PB_DocumentBlock samples come from Weaviate backup at apply time (blocks-source=%s)", args.blocks_source)

    # Stale objects that a rebuild will drop
    stale_hints = [
        "https://teamsbalkans.teamof.top/entity/talk_tbd",
        "https://teamsbalkans.teamof.top/entity/company_microsoft",
        "https://teamsbalkans.teamof.top/entity/event_ue_28",
    ]
    planned_uris = set()
    for cls, objs in planned.items():
        for o in objs:
            planned_uris.add((o.get("properties") or {}).get("fuseki_uri"))
    log.info("Stale graph-cleanup leftovers still in Weaviate (will disappear after --apply if absent from the graph):")
    for uri in stale_hints:
        in_plan = uri in planned_uris
        log.info("  %s  planned=%s", uri, in_plan)

    if not apply:
        log.info("Dry-run finished. No writes were made.")
        log.info(
            "Apply command: python3 %s --apply --model %s --classes %s",
            Path(__file__).resolve(),
            args.model,
            ",".join(classes),
        )
        return 0

    # ------------------------- apply -------------------------
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    schema_path = DUMP_DIR / f"weaviate-schema-pb-{ts}.json"
    class_schemas = backup_pb_schema(schema_path)

    if "PB_DocumentBlock" in classes:
        blocks_path = DUMP_DIR / f"weaviate-blocks-backup-{ts}.json"
        backup_blocks = export_weaviate_blocks(blocks_path)
        if args.blocks_source == "weaviate":
            planned["PB_DocumentBlock"] = backup_blocks
            log.info("Loaded %s blocks from Weaviate backup (emergency source)", len(backup_blocks))
        else:
            log.info("Weaviate block backup saved to %s; index will be loaded from %s",
                     blocks_path, args.blocks_source)

    recreate_classes(class_schemas, classes)

    for cls in classes:
        objs = planned.get(cls) or []
        attach_vectors(objs, args.model, args.batch_size)
        log.info("Uploading %s objects to %s", len(objs), cls)
        inserted = weaviate_batch_insert(objs)
        log.info("Inserted %s/%s into %s", inserted, len(objs), cls)

    log.info("======= Final Weaviate counts =======")
    ok = True
    for cls in classes:
        got = weaviate_count(cls)
        expected = len(planned.get(cls) or [])
        flag = "OK" if got == expected else "MISMATCH"
        if got != expected:
            ok = False
        log.info("  %s: %s (expected %s) %s", cls, got, expected, flag)
    if ok:
        log.info("Apply completed. Graph unchanged. Redis was not touched (no PeopleBalkans cache there).")
        return 0
    log.error("Apply finished with count mismatches. Schema backup: %s", schema_path)
    return 1


if __name__ == "__main__":
    sys.exit(main())
