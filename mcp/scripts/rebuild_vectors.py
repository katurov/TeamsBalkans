#!/usr/bin/env python3
"""Rebuild the PB_* Weaviate classes from the Fuseki graph (the graph is the source of truth).

    python scripts/rebuild_vectors.py            # drop + recreate all PB_* classes and reindex
    python scripts/rebuild_vectors.py --dry-run  # build objects, print counts, write nothing
    python scripts/rebuild_vectors.py --only PB_EventText

Only classes named in PB_CLASSES are touched. Vectors are computed by Weaviate's text2vec-openai
module through the local OpenRouter gateway (baseURL http://127.0.0.1:18080); no model key is needed here.
UUIDs are deterministic: uuid5(NAMESPACE_URL, IRI).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pb_mcp.backends import Fuseki  # noqa: E402
from pb_mcp.catalog import EVENT_T, PERSON_T, ORG_T, SERIES_T, Catalog, load_catalog  # noqa: E402
from pb_mcp.config import get_settings  # noqa: E402
from pb_mcp.index_schema import PB_CLASSES, class_defs  # noqa: E402
from pb_mcp.ns import DCT, ENT, ONT, SCHEMA, entity_uuid, short_id  # noqa: E402
from pb_mcp.redact import redact  # noqa: E402
from pb_mcp.text import snippet  # noqa: E402

log = logging.getLogger("rebuild_vectors")

TEMPLATE_TAILS = ("Event venue and community meetup space in Balkans tech ecosystem.",
                  "Technical talk and presentation in Balkans tech")


def clean(t: str) -> str:
    t = redact(t or "", context="rebuild")
    for tail in TEMPLATE_TAILS:
        t = t.replace(tail, "")
    return " ".join(t.split())


def _v(r, k):
    c = r.get(k)
    return c["value"] if c else ""


def city_of(cat: Catalog, place: str) -> str:
    for parent in cat.objects(place, SCHEMA + "containedInPlace") + cat.subjects(place, SCHEMA + "containsPlace"):
        if cat.kind(parent) == "Place":
            return cat.label(parent)
    return ""


def build_entities(cat: Catalog) -> list[dict]:
    objs = []
    for iri in sorted(set(cat.names) | set(cat.alts)):
        if not iri.startswith(ENT) or cat.is_private(iri):
            continue
        types = cat.types.get(iri, set())
        if types & EVENT_T and not types & SERIES_T:
            continue
        kind = cat.kind(iri)
        names = cat.all_names(iri)
        name = clean(cat.label(iri))
        alts = [clean(n) for n in names if clean(n) != name][:15]
        desc = clean(cat.description(iri))
        jobs = []
        affs = [cat.label(o) for o in cat.objects(iri, SCHEMA + "worksFor", SCHEMA + "affiliation", SCHEMA + "memberOf")]
        city = ""
        if kind == "Place":
            city = city_of(cat, iri)
        talks = []
        if types & (PERSON_T | ORG_T):
            evs = set(cat.objects(iri, ONT + "speakerAt", SCHEMA + "performerIn", ONT + "participantIn")) | set(
                cat.subjects(iri, SCHEMA + "performer", ONT + "speaker", ONT + "hasSpeaker", SCHEMA + "organizer", SCHEMA + "sponsor"))
            talks = sorted(evs, key=lambda e: cat.date(e), reverse=True)[:12]
        topics = [cat.label(o) for o in cat.objects(iri, SCHEMA + "about", SCHEMA + "knowsAbout")][:10]
        made = [cat.label(o) for o in cat.objects(iri, SCHEMA + "manufacturer", SCHEMA + "creator")] + \
               [cat.label(s) for s in cat.subjects(iri, SCHEMA + "manufacturer")]
        parts = [name, " / ".join(alts), kind, desc, "; ".join(jobs), ("works for: " + ", ".join(affs)) if affs else "",
                 ("city: " + city) if city else "", ("topics: " + ", ".join(topics)) if topics else "",
                 ("related: " + ", ".join(made)) if made else "",
                 ("events/talks: " + "; ".join(cat.label(t) for t in talks)) if talks else ""]
        objs.append({"class": "PB_Entity", "id": entity_uuid(iri), "properties": {
            "iri": iri, "slug": short_id(iri), "kind": kind, "name": name, "alt_names": alts, "description": desc,
            "job_titles": jobs, "affiliations": affs[:10], "city": city,
            "search_text": "\n".join(p for p in parts if p)[:6000]}})
    return objs


async def add_jobtitles(fuseki: Fuseki, objs: list[dict]):
    rows = await fuseki.select("SELECT ?s ?v WHERE { ?s schema:jobTitle ?v }", timeout=60)
    jt: dict[str, list[str]] = {}
    for r in rows:
        jt.setdefault(_v(r, "s"), []).append(clean(_v(r, "v")))
    for o in objs:
        j = sorted(set(jt.get(o["properties"]["iri"], [])))
        if j:
            o["properties"]["job_titles"] = j
            o["properties"]["search_text"] += "\njob: " + "; ".join(j)


def build_events(cat: Catalog) -> list[dict]:
    objs = []
    for iri, types in cat.types.items():
        if not iri.startswith(ENT) or not types & EVENT_T or cat.is_private(iri) or types & SERIES_T:
            continue
        title = clean(cat.label(iri))
        alts = [clean(n) for n in cat.all_names(iri) if clean(n) != title][:10]
        locs = cat.objects(iri, SCHEMA + "location")
        loc = ", ".join(cat.label(l) for l in locs)
        city = ", ".join(sorted({city_of(cat, l) for l in locs} - {""}))
        orgs = [cat.label(o) for o in cat.objects(iri, SCHEMA + "organizer")]
        spk = sorted({cat.label(p) for p in cat.objects(iri, SCHEMA + "performer", ONT + "speaker", ONT + "hasSpeaker", ONT + "moderator")
                      + cat.subjects(iri, ONT + "speakerAt", SCHEMA + "performerIn")})
        parents = cat.objects(iri, SCHEMA + "superEvent", SCHEMA + "isPartOf", ONT + "presentedAt") + cat.subjects(iri, SCHEMA + "subEvent")
        parent = " / ".join(dict.fromkeys(cat.label(p) for p in parents))
        topics = [cat.label(o) for o in cat.objects(iri, SCHEMA + "about")]
        desc = clean(cat.description(iri))
        date = cat.date(iri)
        parts = [f"[{date}] {title}" if date and not title.startswith("[") else title, " / ".join(alts), cat.kind(iri),
                 ("place: " + loc + (f" ({city})" if city else "")) if loc else "",
                 ("organizers: " + ", ".join(orgs)) if orgs else "", ("speakers: " + ", ".join(spk)) if spk else "",
                 ("part of: " + parent) if parent else "", ("topics: " + ", ".join(topics)) if topics else "", desc]
        objs.append({"class": "PB_EventText", "id": entity_uuid(iri), "properties": {
            "iri": iri, "slug": short_id(iri), "kind": cat.kind(iri), "title": title, "alt_titles": alts, "date": date,
            "end_date": (cat.end.get(iri) or "")[:10], "location": loc, "city": city, "organizers": orgs, "speakers": spk,
            "parent": parent, "summary": snippet(desc, 2000), "search_text": "\n".join(p for p in parts if p)[:6000]}})
    return objs


def related_to_doc(cat: Catalog, doc: str) -> list[str]:
    rel = set(cat.subjects(doc, DCT + "source", ONT + "hasDocument", SCHEMA + "video", SCHEMA + "recordedIn", ONT + "recording",
                           SCHEMA + "subjectOf")) | set(cat.objects(doc, SCHEMA + "about", SCHEMA + "recordedAt", SCHEMA + "isPartOf"))
    return sorted(r for r in rel if r.startswith(ENT) and not cat.is_private(r))


async def build_blocks(fuseki: Fuseki, cat: Catalog) -> list[dict]:
    rows = await fuseki.select("""SELECT ?doc ?b ?seq ?text ?del WHERE {
        ?doc pb:hasVectorBlock ?b . ?b schema:text ?text .
        OPTIONAL { ?b pb:sequenceIndex ?seq } OPTIONAL { ?b pb:isDeleted ?del }
        FILTER NOT EXISTS { ?doc a schema:EmailMessage } }""", timeout=120)
    objs, seen = [], set()
    for r in rows:
        doc, b, text = _v(r, "doc"), _v(r, "b"), clean(_v(r, "text"))
        if not text or cat.is_private(doc) or _v(r, "del").lower() == "true" or b in seen:
            continue
        seen.add(b)
        try:
            seq = int(float(_v(r, "seq") or 0))
        except ValueError:
            seq = 0
        title = clean(cat.label(doc))
        rel = related_to_doc(cat, doc)
        rel_titles = "; ".join(cat.label(x) for x in rel[:5])
        objs.append({"class": "PB_DocumentBlock", "id": entity_uuid(b), "properties": {
            "iri": b, "doc_iri": doc, "doc_slug": short_id(doc), "doc_title": title, "related_iris": rel,
            "sequence_index": seq, "content": text,
            "search_text": f"{title}\n{rel_titles}\n{text}"[:7000]}})
    return objs


async def build_quotes(fuseki: Fuseki, cat: Catalog) -> list[dict]:
    rows = await fuseki.select("""SELECT ?q ?text ?src ?subj ?del WHERE {
        ?q a pb:CanonicalQuote ; pb:canonicalText ?text .
        OPTIONAL { ?q pb:isDeleted ?del }
        OPTIONAL { ?occ pb:hasCanonicalQuote ?q . OPTIONAL { ?occ dcterms:source ?src }
                   OPTIONAL { ?fa pb:hasEvidenceQuote ?occ ; pb:subject ?subj } } }""", timeout=120)
    by: dict[str, dict] = {}
    for r in rows:
        q, text = _v(r, "q"), clean(_v(r, "text"))
        if _v(r, "del").lower() == "true" or not text:
            continue
        if len(text) < 50 and len(text.split()) < 8:
            continue  # evidence fragments like "Product Manager" are not quotes
        d = by.setdefault(q, {"text": text, "src": "", "subj": set()})
        src = _v(r, "src")
        if src and not cat.is_private(src):
            d["src"] = d["src"] or src
        if _v(r, "subj") and not cat.is_private(_v(r, "subj")):
            d["subj"].add(_v(r, "subj"))
    objs = []
    for q, d in by.items():
        subj = sorted(d["subj"])
        st = [cat.label(s) for s in subj][:10]
        src_t = cat.label(d["src"]) if d["src"] else ""
        objs.append({"class": "PB_CanonicalQuote", "id": entity_uuid(q), "properties": {
            "iri": q, "text": d["text"][:4000], "source_iri": d["src"], "source_title": src_t, "subject_iris": subj,
            "subject_titles": st, "search_text": f"{d['text'][:5000]}\n{src_t}\n{'; '.join(st)}"}})
    return objs


def wv(s) -> httpx.Client:
    h = {"Content-Type": "application/json"}
    if s.weaviate_api_key:
        h["Authorization"] = f"Bearer {s.weaviate_api_key}"
    return httpx.Client(base_url=s.weaviate_url, headers=h, timeout=300)


def recreate(client: httpx.Client, defs: list[dict], only: set[str]):
    existing = {c["class"] for c in client.get("/v1/schema").json().get("classes", [])}
    for d in defs:
        name = d["class"]
        if name not in only:
            continue
        assert name.startswith("PB_"), name
        if name in existing:
            r = client.delete(f"/v1/schema/{name}")
            r.raise_for_status()
            log.info("dropped %s", name)
        r = client.post("/v1/schema", content=json.dumps(d))
        if r.status_code >= 400:
            raise SystemExit(f"cannot create {name}: HTTP {r.status_code} {r.text[:300]}")
        log.info("created %s", name)


def insert(client: httpx.Client, objs: list[dict], batch: int = 64) -> tuple[int, int]:
    ok = err = 0
    for i in range(0, len(objs), batch):
        chunk = objs[i:i + batch]
        for attempt in range(4):
            r = client.post("/v1/batch/objects", content=json.dumps({"objects": chunk}))
            if r.status_code < 400:
                break
            log.warning("batch HTTP %s, retry %d", r.status_code, attempt + 1)
            time.sleep(3 * (attempt + 1))
        else:
            err += len(chunk)
            continue
        for res in r.json():
            e = (res.get("result") or {}).get("errors")
            if e:
                err += 1
                if err <= 5:
                    log.warning("object %s: %s", res.get("id"), str(e)[:300])
            else:
                ok += 1
        log.info("  %s: %d/%d", chunk[0]["class"], min(i + batch, len(objs)), len(objs))
    return ok, err


async def build_all(only: set[str]) -> dict[str, list[dict]]:
    s = get_settings()
    fuseki = Fuseki(s)
    try:
        cat = await load_catalog(fuseki)
        out: dict[str, list[dict]] = {}
        if "PB_Entity" in only:
            out["PB_Entity"] = build_entities(cat)
            await add_jobtitles(fuseki, out["PB_Entity"])
        if "PB_EventText" in only:
            out["PB_EventText"] = build_events(cat)
        if "PB_DocumentBlock" in only:
            out["PB_DocumentBlock"] = await build_blocks(fuseki, cat)
        if "PB_CanonicalQuote" in only:
            out["PB_CanonicalQuote"] = await build_quotes(fuseki, cat)
        return out
    finally:
        await fuseki.aclose()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", choices=PB_CLASSES, help="rebuild only these classes")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dump", help="write built objects as JSONL to this path (no vectors)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    only = set(a.only or PB_CLASSES)
    objs = asyncio.run(build_all(only))
    for k, v in objs.items():
        log.info("built %s: %d objects", k, len(v))
    if a.dump:
        with open(a.dump, "w") as f:
            for v in objs.values():
                for o in v:
                    f.write(json.dumps(o, ensure_ascii=False) + "\n")
    if a.dry_run:
        return 0
    s = get_settings()
    client = wv(s)
    recreate(client, class_defs(s), only)
    total_err = 0
    for k, v in objs.items():
        ok, err = insert(client, v)
        total_err += err
        log.info("%s inserted ok=%d err=%d", k, ok, err)
    for k in objs:
        r = client.post("/v1/graphql", content=json.dumps({"query": f"{{Aggregate{{{k}{{meta{{count}}}}}}}}"})).json()
        log.info("count %s = %s", k, r["data"]["Aggregate"][k][0]["meta"]["count"])
    return 1 if total_err else 0


if __name__ == "__main__":
    raise SystemExit(main())
