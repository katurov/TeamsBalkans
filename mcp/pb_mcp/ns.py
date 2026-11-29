"""Namespaces, CURIEs and id normalisation."""
from __future__ import annotations

import re
import uuid as _uuid

BASE = "https://teamsbalkans.teamof.top/"
ENT = BASE + "entity/"
ONT = BASE + "ontology/"
DOC = BASE + "doc/"
QUOTE = BASE + "quote/"
ASSERT = BASE + "assertion/"
SCHEMA = "https://schema.org/"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
DCT = "http://purl.org/dc/terms/"
XSD = "http://www.w3.org/2001/XMLSchema#"
PROV = "http://www.w3.org/ns/prov#"
SKOS = "http://www.w3.org/2004/02/skos/core#"

# one canonical prefix per namespace
PREFIXES: dict[str, str] = {
    "pbe": ENT,
    "pb": ONT,
    "pbd": DOC,
    "pbq": QUOTE,
    "pba": ASSERT,
    "schema": SCHEMA,
    "rdf": RDF,
    "rdfs": RDFS,
    "owl": OWL,
    "dcterms": DCT,
    "xsd": XSD,
    "prov": PROV,
    "skos": SKOS,
}
# aliases accepted on input only
INPUT_ALIASES = {"entity": ENT, "ent": ENT, "pb_ent": ENT, "ont": ONT, "ns1": ONT, "dct": DCT}

SLUG_RE = re.compile(r"^[A-Za-z0-9_\-.]+$")
UUID_RE = re.compile(r"^(urn:uuid:)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def sparql_prefix_block() -> str:
    return "\n".join(f"PREFIX {p}: <{iri}>" for p, iri in PREFIXES.items())


def compact(iri: str) -> str:
    """Shorten an IRI to its canonical CURIE (longest namespace wins)."""
    best = None
    for p, ns in PREFIXES.items():
        if iri.startswith(ns) and (best is None or len(ns) > len(best[1])):
            best = (p, ns)
    if best and SLUG_RE.match(iri[len(best[1]):] or "-"):
        return f"{best[0]}:{iri[len(best[1]):]}"
    return iri


def local_name(iri: str) -> str:
    return re.split(r"[/#]", iri.rstrip("/"))[-1]


def entity_uuid(iri: str) -> str:
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, iri))


class InvalidId(ValueError):
    pass


def normalize_id(value: str) -> tuple[str, str]:
    """Return (kind, value) where kind is 'iri' or 'uuid'.

    Accepts slug (person_x), CURIE (pbe:person_x, entity:person_x), path (entity/person_x),
    full IRI, or uuid / urn:uuid. Anything else -> InvalidId (never interpolated into SPARQL).
    """
    v = (value or "").strip().strip("<>").strip()
    if not v:
        raise InvalidId("пустой id")
    if UUID_RE.match(v):
        return "uuid", v.lower().replace("urn:uuid:", "")
    if v.startswith(BASE):
        rest = v[len(BASE):]
        if ".." in rest or not re.match(r"^[A-Za-z0-9_\-./]+$", rest):
            raise InvalidId(f"недопустимый IRI: {v[:80]}")
        return "iri", v
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*):(.+)$", v)
    if m and not v.startswith("http"):
        ns = PREFIXES.get(m.group(1)) or INPUT_ALIASES.get(m.group(1))
        if ns and SLUG_RE.match(m.group(2)):
            return "iri", ns + m.group(2)
        raise InvalidId(f"неизвестный префикс или недопустимые символы: {v[:80]}")
    v2 = v.lstrip("/")
    for sub in ("entity/", "doc/"):
        if v2.startswith(sub):
            slug = v2[len(sub):]
            if SLUG_RE.match(slug) and ".." not in slug:
                return "iri", BASE + sub + slug
            raise InvalidId(f"недопустимый путь: {v[:80]}")
    if SLUG_RE.match(v) and ".." not in v:
        return "iri", ENT + v
    raise InvalidId(f"id должен быть slug (person_x), pbe:slug, полным IRI или uuid; получено: {v[:80]}")


def short_id(iri: str) -> str:
    """Short id usable by every tool: slug for entities, CURIE otherwise."""
    if iri.startswith(ENT):
        return iri[len(ENT):]
    return compact(iri)


def iri_ref(iri: str) -> str:
    """Safe SPARQL IRI reference (only for validated IRIs)."""
    if any(c in iri for c in '<>"{}|\\^` \n\t'):
        raise InvalidId("IRI содержит недопустимые символы")
    return f"<{iri}>"
