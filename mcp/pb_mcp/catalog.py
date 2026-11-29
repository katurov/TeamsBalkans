"""In-memory catalog of the graph (labels, types, edges, dates) loaded from Fuseki.

Used for id resolution, labels, exact-name matching, event filtering and path finding.
Profiles and talks are still read live from Fuseki.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field

from .backends import Fuseki
from .ns import ASSERT, DCT, DOC, ENT, ONT, OWL, PROV, QUOTE, RDF, RDFS, SCHEMA, entity_uuid, local_name, short_id
from .text import fold, fold_variants

log = logging.getLogger("pb_mcp.catalog")

LANG_PRIORITY = ("en", "sr-latn", "sr", "", "hr", "bs", "ru", "bg", "nl")

PERSON_T = {SCHEMA + "Person", ONT + "Person"}
ORG_T = {SCHEMA + "Organization", SCHEMA + "EducationalOrganization", SCHEMA + "Corporation", SCHEMA + "NGO",
         SCHEMA + "GovernmentOrganization", SCHEMA + "NewsMediaOrganization", ONT + "Organization", SCHEMA + "LocalBusiness"}
PLACE_T = {SCHEMA + "Place", SCHEMA + "City", SCHEMA + "Country", SCHEMA + "Hotel", ONT + "Place", ONT + "Stage",
           ONT + "Venue", SCHEMA + "VirtualLocation", SCHEMA + "BarOrPub", SCHEMA + "CafeOrCoffeeShop"}
TALK_T = {ONT + "Talk", ONT + "Workshop", ONT + "Panel"}
SERIES_T = {SCHEMA + "EventSeries", ONT + "EventSeries"}
EVENT_T = {SCHEMA + "Event", ONT + "Event", SCHEMA + "Hackathon", SCHEMA + "BusinessEvent", SCHEMA + "ExhibitionEvent",
           SCHEMA + "EducationEvent", SCHEMA + "SocialEvent", ONT + "Hackathon"} | TALK_T
VIDEO_T = {SCHEMA + "VideoObject"}
PRODUCT_T = {ONT + "Product", SCHEMA + "Product", SCHEMA + "SoftwareApplication", SCHEMA + "Brand"}
PROJECT_T = {ONT + "HackathonProject", SCHEMA + "Project"}
TOPIC_T = {ONT + "Topic", SCHEMA + "DefinedTerm"}
DOC_T = {SCHEMA + "CreativeWork", ONT + "DocumentDescriptor", SCHEMA + "DigitalDocument", SCHEMA + "Article"}
PRIVATE_T = {SCHEMA + "EmailMessage"}

KIND_RULES = [
    ("Person", PERSON_T), ("Talk", TALK_T), ("EventSeries", SERIES_T), ("Event", EVENT_T), ("Organization", ORG_T),
    ("Place", PLACE_T), ("Product", PRODUCT_T), ("Project", PROJECT_T), ("Video", VIDEO_T), ("Topic", TOPIC_T),
    ("Document", DOC_T),
]

TECH_PREDICATES = {
    ONT + "uuid", SCHEMA + "identifier", ONT + "version", ONT + "isDeleted", ONT + "accessPolicy", DCT + "created",
    DCT + "modified", ONT + "startVectorBlockId", ONT + "sequenceIndex", ONT + "hasVectorBlock", ONT + "charOffsetStart",
    ONT + "spanLength", ONT + "textSha256", ONT + "canonicalUrn", ONT + "fileUri", ONT + "docType",
}
FORBIDDEN_PREDICATES = {SCHEMA + "articleBody", SCHEMA + "sender", SCHEMA + "recipient", SCHEMA + "email",
                        SCHEMA + "telephone", SCHEMA + "faxNumber", ONT + "email", ONT + "phone"}
LABEL_PREDICATES = [SCHEMA + "name", SCHEMA + "alternateName", RDFS + "label", SCHEMA + "headline", ONT + "canonicalText"]


def is_tech_predicate(p: str) -> bool:
    return p in TECH_PREDICATES or p.startswith(PROV)


def kind_of(types: set[str]) -> str:
    for k, ts in KIND_RULES:
        if types & ts:
            return k
    return "Thing"


def lang_rank(lang: str) -> int:
    lang = (lang or "").lower()
    return LANG_PRIORITY.index(lang) if lang in LANG_PRIORITY else len(LANG_PRIORITY)


def _v(row: dict, k: str) -> str:
    c = row.get(k)
    return c["value"] if c else ""


def _lang(row: dict, k: str) -> str:
    c = row.get(k)
    return c.get("xml:lang", "") if c else ""


@dataclass
class Catalog:
    types: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    names: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))   # schema:name / rdfs:label
    alts: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))
    descs: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))
    start: dict[str, str] = field(default_factory=dict)
    end: dict[str, str] = field(default_factory=dict)
    addresses: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    out: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))   # s -> [(p, o)]
    inc: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: defaultdict(list))   # o -> [(p, s)]
    uuid_to_iri: dict[str, str] = field(default_factory=dict)
    private: set[str] = field(default_factory=set)
    private_literal_hashes: set[str] = field(default_factory=set)
    name_index: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))  # folded name -> iris
    loaded_at: float = 0.0
    triple_count: int = 0

    # ---------------------------------------------------------------- labels
    def label(self, iri: str) -> str:
        vals = self.names.get(iri) or self.alts.get(iri)
        if not vals:
            return local_name(iri)
        return sorted(vals, key=lambda x: (lang_rank(x[1]), len(x[0])))[0][0]

    def all_names(self, iri: str) -> list[str]:
        seen, out = set(), []
        for t, _l in (self.names.get(iri, []) + self.alts.get(iri, [])):
            k = fold(t)
            if k and k not in seen:
                seen.add(k)
                out.append(t)
        return out

    def description(self, iri: str) -> str:
        vals = self.descs.get(iri)
        if not vals:
            return ""
        return sorted(vals, key=lambda x: (lang_rank(x[1]), -len(x[0])))[0][0]

    def kind(self, iri: str) -> str:
        return kind_of(self.types.get(iri, set()))

    def date(self, iri: str) -> str:
        return (self.start.get(iri) or "")[:10]

    def exists(self, iri: str) -> bool:
        return iri in self.types or iri in self.names

    def is_private(self, iri: str) -> bool:
        return iri in self.private

    def is_event(self, iri: str) -> bool:
        return bool(self.types.get(iri, set()) & EVENT_T)

    def literal_is_private(self, value: str) -> bool:
        return _h(value) in self.private_literal_hashes

    def resolve_uuid(self, u: str) -> str | None:
        return self.uuid_to_iri.get(u.lower())

    def objects(self, s: str, *preds: str) -> list[str]:
        ps = set(preds)
        return [o for p, o in self.out.get(s, []) if p in ps]

    def subjects(self, o: str, *preds: str) -> list[str]:
        ps = set(preds)
        return [s for p, s in self.inc.get(o, []) if p in ps]

    def ref(self, iri: str):
        from .models import Ref
        return Ref(id=short_id(iri), name=self.label(iri), type=self.kind(iri), date=self.date(iri) or None)

    def match_names(self, query: str) -> list[str]:
        """Exact (folded) name / alternateName matches."""
        hits: set[str] = set()
        for v in fold_variants(query):
            hits |= self.name_index.get(v, set())
        return [h for h in hits if not self.is_private(h)]

    def fuzzy(self, query: str, n: int = 3) -> list[str]:
        import difflib
        q = fold(query)
        if not q:
            return []
        keys = difflib.get_close_matches(q, list(self.name_index.keys()), n=n * 3, cutoff=0.6)
        out: list[str] = []
        for k in keys:
            for iri in sorted(self.name_index[k]):
                if iri not in out and not self.is_private(iri):
                    out.append(iri)
        # also slug similarity
        if len(out) < n:
            slugs = {local_name(i): i for i in self.types if i.startswith(ENT)}
            for k in difflib.get_close_matches(q.replace(" ", "_"), list(slugs), n=n, cutoff=0.6):
                if slugs[k] not in out:
                    out.append(slugs[k])
        return out[:n]

    # ---------------------------------------------------------------- places
    def cities_of_place(self, place: str, depth: int = 0) -> set[str]:
        """Folded names of a place, its parents (containedInPlace) and its address literal."""
        if depth > 3:
            return set()
        out = {fold(n) for n in self.all_names(place)}
        for a in self.addresses.get(place, []):
            out.add(fold(a))
        for parent in self.objects(place, SCHEMA + "containedInPlace") + self.subjects(place, SCHEMA + "containsPlace"):
            out |= self.cities_of_place(parent, depth + 1)
        return out


def _h(value: str) -> str:
    return hashlib.sha1(" ".join(value.split()).lower().encode("utf-8")).hexdigest()


ENT_FILTER = f'(STRSTARTS(STR(?s), "{ENT}") || STRSTARTS(STR(?s), "{DOC}"))'


async def load_catalog(fuseki: Fuseki) -> Catalog:
    t0 = time.time()
    c = Catalog()
    q_types = f"SELECT ?s ?t WHERE {{ ?s a ?t FILTER {ENT_FILTER} }}"
    q_labels = f"""SELECT ?s ?p ?v WHERE {{ VALUES ?p {{ {' '.join('<'+p+'>' for p in LABEL_PREDICATES + [SCHEMA + 'description', RDFS + 'comment'])} }}
        ?s ?p ?v FILTER(isLiteral(?v)) FILTER {ENT_FILTER} }}"""
    q_dates = f"SELECT ?s ?p ?v WHERE {{ VALUES ?p {{ schema:startDate schema:endDate }} ?s ?p ?v FILTER {ENT_FILTER} }}"
    q_addr = """SELECT ?s ?v WHERE { { ?s schema:address ?v FILTER(isLiteral(?v)) } UNION
        { ?s schema:address ?a . ?a schema:addressLocality|schema:streetAddress ?v } }"""
    q_edges = f"""SELECT ?s ?p ?o WHERE {{ ?s ?p ?o FILTER(isIRI(?o)) FILTER(?p != rdf:type)
        FILTER {ENT_FILTER} FILTER(STRSTARTS(STR(?o), "{ENT}") || STRSTARTS(STR(?o), "{DOC}")) }}"""
    q_uuid = f"SELECT ?s ?u WHERE {{ ?s pb:uuid|schema:identifier ?u FILTER {ENT_FILTER} }}"
    q_private = """SELECT DISTINCT ?s WHERE { { ?s a schema:EmailMessage } UNION
        { ?s pb:accessPolicy ?ap FILTER(?ap != pb:Public) } }"""
    q_priv_lit = """SELECT ?v WHERE { { ?s a schema:EmailMessage . ?s ?p ?v FILTER(isLiteral(?v)) } UNION
        { ?s schema:articleBody|schema:email|schema:telephone|schema:sender|schema:recipient ?v FILTER(isLiteral(?v)) } }"""
    q_count = "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"
    res = await asyncio.gather(*(fuseki.select(q, timeout=60) for q in
                                 (q_types, q_labels, q_dates, q_addr, q_edges, q_uuid, q_private, q_priv_lit, q_count)))
    types, labels, dates, addrs, edges, uuids, private, priv_lit, count = res
    for r in types:
        c.types[_v(r, "s")].add(_v(r, "t"))
    for r in private:
        c.private.add(_v(r, "s"))
    for r in labels:
        s, p, v, lang = _v(r, "s"), _v(r, "p"), _v(r, "v"), _lang(r, "v")
        if p in (SCHEMA + "description", RDFS + "comment"):
            c.descs[s].append((v, lang))
        elif p in (SCHEMA + "name", RDFS + "label", ONT + "canonicalText"):
            c.names[s].append((v, lang))
        elif p == SCHEMA + "headline":
            if s not in c.private:
                c.alts[s].append((v, lang))
        else:
            c.alts[s].append((v, lang))
    for r in dates:
        (c.start if _v(r, "p").endswith("startDate") else c.end).setdefault(_v(r, "s"), _v(r, "v"))
    for r in addrs:
        c.addresses[_v(r, "s")].append(_v(r, "v"))
    for r in edges:
        s, p, o = _v(r, "s"), _v(r, "p"), _v(r, "o")
        if p in TECH_PREDICATES:
            continue
        c.out[s].append((p, o))
        c.inc[o].append((p, s))
    for iri in list(c.types.keys()) + list(c.names.keys()):
        c.uuid_to_iri.setdefault(entity_uuid(iri), iri)
    for r in uuids:
        u = _v(r, "u").lower().replace("urn:uuid:", "")
        if len(u) == 36:
            c.uuid_to_iri.setdefault(u, _v(r, "s"))
    public_labels = {_h(t) for iri, vals in list(c.names.items()) + list(c.alts.items()) if iri not in c.private for t, _ in vals}
    for r in priv_lit:
        v = _v(r, "v")
        if len(v) >= 12 and _h(v) not in public_labels:
            c.private_literal_hashes.add(_h(v))
    for iri in set(c.names) | set(c.alts):
        if iri in c.private or not iri.startswith(ENT):
            continue
        for t, _ in c.names.get(iri, []) + c.alts.get(iri, []):
            for v in fold_variants(t):
                c.name_index[v].add(iri)
        c.name_index[fold(local_name(iri).replace("_", " "))].add(iri)
    c.triple_count = int(_v(count[0], "n")) if count else 0
    c.loaded_at = time.time()
    log.info("catalog loaded: %d typed nodes, %d edges, %d private, %.1fs", len(c.types), len(edges), len(c.private), time.time() - t0)
    return c


class CatalogHolder:
    def __init__(self, fuseki: Fuseki, ttl: int):
        self.fuseki = fuseki
        self.ttl = ttl
        self._cat: Catalog | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> Catalog:
        if self._cat is None:
            async with self._lock:
                if self._cat is None:
                    self._cat = await load_catalog(self.fuseki)
        elif time.time() - self._cat.loaded_at > self.ttl and not self._lock.locked():
            asyncio.create_task(self._refresh())
        return self._cat

    async def _refresh(self):
        async with self._lock:
            try:
                self._cat = await load_catalog(self.fuseki)
            except Exception as e:  # keep the old catalog
                log.warning("catalog refresh failed: %s", type(e).__name__)
                if self._cat:
                    self._cat.loaded_at = time.time()

    @property
    def loaded(self) -> Catalog | None:
        return self._cat
