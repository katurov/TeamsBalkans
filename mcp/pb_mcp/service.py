"""Tool logic (independent of MCP wiring so it can be unit/integration tested)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import defaultdict, deque
from typing import Any, Optional

from rdflib import Graph, Literal, URIRef

from . import models as M
from .backends import BackendError, Fuseki, Weaviate, gql_str
from .catalog import (EVENT_T, FORBIDDEN_PREDICATES, PRIVATE_T, SERIES_T, TALK_T, Catalog, CatalogHolder, is_tech_predicate)
from .config import Settings
from .ns import (DCT, ENT, ONT, OWL, PREFIXES, RDF, RDFS, SCHEMA, InvalidId, compact, entity_uuid, iri_ref,
                 normalize_id, short_id)
from .public_graph import PublicGraph, PublicGraphError
from .redact import redact, redact_obj
from .sparql_guard import SparqlRejected, guard
from .text import city_keys, fold, snippet, tokens

log = logging.getLogger("pb_mcp.service")


class ToolFailure(Exception):
    def __init__(self, code: str, message: str, hint: str = "", candidates: Optional[list[str]] = None):
        self.code, self.message, self.hint, self.candidates = code, message, hint, candidates or []
        super().__init__(self.render())

    def render(self) -> str:
        s = f"{self.code}: {self.message}"
        if self.candidates:
            s += " Did you mean: " + ", ".join(self.candidates) + "."
        if self.hint:
            s += " Hint: " + self.hint
        return s


S, O = SCHEMA, ONT
# (direction, predicate) -> group
GROUPS_OUT = {
    O + "speakerAt": "speaking", S + "performerIn": "speaking", O + "moderatorOf": "speaking",
    O + "participantIn": "participation",
    O + "organizerOf": "organizing", O + "hostOf": "organizing", O + "judgeOf": "organizing", O + "mentorOf": "organizing",
    S + "organizer": "organizers", O + "hasHost": "organizers",
    S + "location": "location",
    S + "worksFor": "affiliations", S + "affiliation": "affiliations", S + "memberOf": "affiliations", S + "alumniOf": "affiliations",
    S + "founder": "members", S + "employee": "members", S + "member": "members",
    S + "superEvent": "part_of", S + "isPartOf": "part_of", O + "presentedAt": "part_of", O + "submittedTo": "part_of",
    S + "containedInPlace": "part_of",
    S + "subEvent": "sub_events", S + "containsPlace": "sub_events", S + "hasPart": "sub_events",
    O + "creatorOf": "works",
    S + "creator": "created_by", S + "author": "created_by", S + "contributor": "created_by",
    O + "sponsorOf": "sponsorship", S + "sponsor": "sponsors", S + "funder": "sponsors",
    S + "manufacturer": "manufacturer", S + "about": "topics", S + "knowsAbout": "topics",
    S + "video": "recordings", S + "recordedIn": "recordings", O + "recording": "recordings",
    DCT + "source": "documents", O + "hasDocument": "documents",
    S + "performer": "speaking_people", O + "speaker": "speaking_people", O + "hasSpeaker": "speaking_people",
    O + "moderator": "speaking_people", O + "hasParticipant": "participants", S + "attendee": "participants",
}
GROUPS_IN = {
    S + "performer": "speaking", O + "speaker": "speaking", O + "hasSpeaker": "speaking", O + "moderator": "speaking",
    O + "hasParticipant": "participation", S + "attendee": "participation",
    S + "organizer": "organizing", O + "hasHost": "organizing",
    S + "location": "events_here",
    S + "worksFor": "members", S + "affiliation": "members", S + "memberOf": "members", S + "alumniOf": "members",
    S + "founder": "affiliations", S + "employee": "affiliations",
    S + "superEvent": "sub_events", S + "isPartOf": "sub_events", O + "presentedAt": "sub_events", O + "submittedTo": "sub_events",
    S + "containedInPlace": "sub_events",
    S + "subEvent": "part_of", S + "containsPlace": "part_of", S + "hasPart": "part_of",
    S + "creator": "works", S + "author": "works", S + "contributor": "works",
    O + "creatorOf": "created_by",
    S + "sponsor": "sponsorship", S + "funder": "sponsorship", O + "sponsorOf": "sponsors",
    S + "manufacturer": "products", S + "about": "mentioned_in", S + "knowsAbout": "mentioned_in",
    DCT + "source": "cited_by", O + "hasDocument": "recording_of", S + "video": "recording_of", S + "recordedIn": "recording_of",
    O + "speakerAt": "speaking_people", S + "performerIn": "speaking_people", O + "participantIn": "participants",
}
GROUP_TITLES = {
    "speaking": "Talks given", "participation": "Participation", "organizing": "Organizing / hosting",
    "organizers": "Organizers", "events_here": "Events here", "works": "Works",
    "created_by": "Authors", "affiliations": "Affiliations", "members": "People / staff", "sponsorship": "Sponsorship",
    "sponsors": "Sponsors", "part_of": "Part of", "sub_events": "Includes", "location": "Location",
    "products": "Products", "manufacturer": "Manufacturer", "topics": "Topics", "mentioned_in": "Mentioned in",
    "recordings": "Recordings", "documents": "Documents", "cited_by": "Cited as a source by",
    "recording_of": "Recording/document of", "speaking_people": "Speakers", "participants": "Participants",
    "aliases": "Aliases", "other": "Other relations",
}
GROUP_ORDER = list(GROUP_TITLES)
SPEAKER_P_OUT = [S + "performer", O + "speaker", O + "hasSpeaker"]
SPEAKER_P_IN = [O + "speakerAt", S + "performerIn"]
PARENT_P = [S + "superEvent", S + "isPartOf", O + "presentedAt"]
LITERAL_HIDE = {S + "name", S + "alternateName", RDFS + "label", S + "description"}
CLASS_OF = {"entity": "PB_Entity", "event": "PB_EventText", "talk": "PB_EventText", "block": "PB_DocumentBlock", "quote": "PB_CanonicalQuote"}
PROPS = {
    "PB_Entity": "iri slug kind name description city search_text",
    "PB_EventText": "iri slug kind title date location city summary search_text",
    "PB_DocumentBlock": "iri doc_iri doc_slug doc_title related_iris sequence_index content",
    "PB_CanonicalQuote": "iri text source_iri source_title subject_iris",
}
BM25_PROPS = {
    "PB_Entity": ["name^3", "alt_names^2", "job_titles", "description", "search_text"],
    "PB_EventText": ["title^3", "alt_titles^2", "speakers^2", "organizers", "location", "search_text"],
    "PB_DocumentBlock": ["doc_title^2", "content"],
    "PB_CanonicalQuote": ["text^2", "source_title", "subject_titles"],
}


def _val(r: dict, k: str) -> str:
    c = r.get(k)
    return c["value"] if c else ""


def _date_ok(d: str, date_from: Optional[str], date_to: Optional[str]) -> bool:
    if not (date_from or date_to):
        return True
    if not d:
        return False
    d = d[:10]
    if date_from and d < date_from[:10]:
        return False
    if date_to and d > date_to[:10]:
        return False
    return True


def _check_date(v: Optional[str], name: str) -> Optional[str]:
    if not v:
        return None
    v = v.strip()
    if re.fullmatch(r"\d{4}", v):
        return v + ("-01-01" if name == "date_from" else "-12-31")
    if re.fullmatch(r"\d{4}-\d{2}", v):
        return v + ("-01" if name == "date_from" else "-31")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        raise ToolFailure("invalid_argument", f"{name} must be YYYY-MM-DD (or YYYY / YYYY-MM), got {v!r}")
    return v


# ---------------------------------------------------------------- answer language (ask)
LANG_NAMES = {"ru": "Russian", "en": "English", "sr": "Serbian", "hr": "Croatian", "bs": "Bosnian", "me": "Montenegrin",
              "mk": "Macedonian", "sl": "Slovenian", "bg": "Bulgarian", "uk": "Ukrainian", "be": "Belarusian", "de": "German",
              "fr": "French", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "pl": "Polish", "cs": "Czech",
              "sq": "Albanian", "ro": "Romanian", "hu": "Hungarian", "el": "Greek", "tr": "Turkish", "nl": "Dutch"}
NO_DATA = {"ru": "В графе PeopleBalkans нет данных по этому вопросу.",
           "en": "The PeopleBalkans graph has no data on this question.",
           "sr": "U grafu PeopleBalkans nema podataka o ovom pitanju."}
NO_DATA_MARKERS = ("нет данных", "no data", "nema podataka", "нема података", "has no information", "нет информации")
_SR_CYR = set("ђћџљњј")
_RU_ONLY = set("ыэъё")
_SR_LAT = set("čćšžđ")
_SR_WORDS = {"ko", "šta", "sta", "gde", "gdje", "kada", "kad", "koji", "koja", "koje", "je", "su", "li", "o", "u", "na", "iz",
             "sa", "za", "od", "da", "ili", "ima", "bilo", "kako", "zašto", "zasto", "govorio", "govorila", "predavanje",
             "predavanja", "događaj", "dogadjaj", "događaji", "održan", "održano", "beogradu", "novom", "sadu", "nišu"}
_EN_WORDS = {"who", "what", "where", "when", "which", "how", "why", "is", "are", "was", "were", "the", "a", "an", "of", "in",
             "on", "at", "about", "did", "does", "do", "spoke", "talk", "talks", "event", "events", "and", "or", "for", "with"}


def detect_language(text: str) -> str:
    """ISO 639-1 code of the question language: ru / sr / en (heuristic), '' when unsure."""
    t = (text or "").lower()
    cyr = [c for c in t if "\u0400" <= c <= "\u04ff"]
    lat = [c for c in t if "a" <= c <= "z" or c in _SR_LAT]
    if len(cyr) >= len(lat) and cyr:
        if any(c in _SR_CYR for c in cyr) and not any(c in _RU_ONLY for c in cyr):
            return "sr"
        if any(c in "єіїґ" for c in cyr):
            return "uk"
        return "ru"
    if any(c in _SR_LAT for c in t):
        return "sr"
    words = re.findall(r"[a-zčćšžđ]+", t)
    sr = sum(w in _SR_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    if sr > en:
        return "sr"
    if en > 0:
        return "en"
    return ""


def build_ask_prompt(question: str, ctx: str, lang: str = "") -> str:
    """LLM task for ask: answer strictly from the sources, in the language of the question."""
    name = LANG_NAMES.get(lang)
    if name:
        script = ""
        if lang == "sr":
            script = " (Cyrillic script)" if re.search(r"[\u0400-\u04ff]", question) else " (Latin script)"
        rule = (f"LANGUAGE: write every claim text in {name}{script}, the language of the question, even when the sources "
                f"are in other languages (translate the facts; keep names, titles and ids as they are in the sources). ")
    else:
        rule = ("LANGUAGE: write every claim text in the same language as the question, even when the sources are in other "
                "languages (translate the facts; keep names, titles and ids as they are in the sources). ")
    return (
        "You are an analyst of the Balkan tech community. Answer the question using ONLY the sources below "
        "(ignore the attached database object). " + rule + "Be brief (up to 6 claims). "
        "Every claim must rest on 1-3 sources from the list; cite only sources that really contain the fact. "
        "If there is no data, say so in one claim with an empty source list. "
        "Do not invent facts; never include contact details (emails, phone numbers). "
        'Return strictly JSON without any commentary: {"claims":[{"text":"...","sources":["S1"]}]}\n\n'
        f"Question: {question}\n\nSources:\n{ctx}"
    )


class Service:
    def __init__(self, s: Settings):
        self.s = s
        self.fuseki = Fuseki(s)
        self.weaviate = Weaviate(s)
        self.catalog = CatalogHolder(self.fuseki, s.catalog_ttl_s)
        self.public = PublicGraph()

    async def aclose(self):
        self.public.close()
        await self.fuseki.aclose()
        await self.weaviate.aclose()

    async def cat(self) -> Catalog:
        try:
            return await self.catalog.get()
        except BackendError as e:
            raise ToolFailure(e.code, e.message, "the graph is temporarily unavailable, retry later")

    # ------------------------------------------------------------------ ids
    async def resolve(self, value: str, cat: Optional[Catalog] = None) -> str:
        cat = cat or await self.cat()
        try:
            kind, v = normalize_id(value)
        except InvalidId as e:
            byname = cat.match_names(value)
            if len(byname) == 1:
                return byname[0]
            if len(byname) > 1:
                self._raise_ambiguous(value, [short_id(i) for i in byname[:5]])
            raise ToolFailure("invalid_argument", str(e), "use search to find the id", [short_id(i) for i in cat.fuzzy(value)])
        if kind == "uuid":
            iri = cat.resolve_uuid(v)
            if not iri:
                raise ToolFailure("not_found", f"uuid {v} not found", "use search")
        else:
            iri = v
        if cat.is_private(iri):
            raise ToolFailure("not_found", f"{short_id(iri)} not found (not a public resource)")
        if not cat.exists(iri):
            # maybe a name was given in slug form
            byname = cat.match_names(value)
            if len(byname) == 1:
                return byname[0]
            cands = [short_id(i) for i in (byname[:3] or cat.fuzzy(value))]
            raise ToolFailure("not_found", f"{short_id(iri)} not found in the graph", "call search(query) and take the id from the result", cands)
        return iri

    def _raise_ambiguous(self, value, cands):
        raise ToolFailure("ambiguous", f"the name {value!r} matches several entities", "pass one of the ids", cands)

    # ------------------------------------------------------------------ search
    async def _wv_query(self, cls: str, query: str, n: int, alpha: float, rerank: bool) -> list[dict]:
        props = PROPS[cls]
        bm = ",".join(gql_str(p) for p in BM25_PROPS[cls])
        rr = f'rerank(property:"search_text", query:{gql_str(query)}){{score}}' if rerank and cls != "PB_DocumentBlock" else ""
        if rerank and cls == "PB_DocumentBlock":
            rr = f'rerank(property:"content", query:{gql_str(query)}){{score}}'
        q = (f"{{Get{{{cls}(hybrid:{{query:{gql_str(query)}, alpha:{alpha}, properties:[{bm}]}}, limit:{n})"
             f"{{{props} _additional{{id score explainScore {rr}}}}}}}}}")
        d = await self.weaviate.graphql(q, timeout=45)
        return d.get("Get", {}).get(cls) or []

    def _reason(self, query: str, text: str, explain: str, rr: Optional[float]) -> str:
        parts = []
        qt = set(tokens(query))
        tt = set(tokens(text))
        common = sorted(qt & tt)
        ex = (explain or "").lower()
        if common:
            orig = {}
            for w in re.findall(r"\w+", query):
                for t in tokens(w):
                    orig.setdefault(t, w)
            parts.append("BM25: matched words " + ", ".join(f"«{orig.get(w, w)}»" for w in common[:6]))
        if "vector" in ex or not common:
            parts.append("vector (semantic) similarity")
        if rr is not None:
            parts.append(f"reranker {rr:.2f}")
        return "; ".join(parts)

    async def search(self, query: str, type: str = "all", city: Optional[str] = None, date_from: Optional[str] = None,
                     date_to: Optional[str] = None, limit: int = 10, alpha: float = 0.5, offset: int = 0) -> M.SearchResult:
        query = (query or "").strip()
        if not query:
            raise ToolFailure("invalid_argument", "query is empty", "pass a name, topic or question")
        if type not in ("all", "entity", "event", "talk", "block", "quote"):
            raise ToolFailure("invalid_argument", f"type={type!r} is not allowed", "allowed: all, entity, event, talk, block, quote")
        limit = max(1, min(int(limit), 50))
        offset = max(0, int(offset))
        alpha = max(0.0, min(float(alpha), 1.0))
        date_from, date_to = _check_date(date_from, "date_from"), _check_date(date_to, "date_to")
        cat = await self.cat()
        classes = list(dict.fromkeys(CLASS_OF.values())) if type == "all" else [CLASS_OF[type]]
        want = limit + offset
        n = min(max(want * 3, 15), 100)
        hits: dict[str, M.SearchHit] = {}
        note = None
        reranked = True

        # 1) exact name / alias match from the graph
        if type in ("all", "entity", "event", "talk"):
            for iri in cat.match_names(query):
                k = cat.kind(iri)
                is_ev = cat.is_event(iri) and not (cat.types.get(iri, set()) & SERIES_T)
                kind = ("talk" if k == "Talk" else "event") if is_ev else "entity"
                if type != "all" and kind != type and not (type == "event" and kind == "talk"):
                    continue
                hits[iri] = M.SearchHit(id=short_id(iri), uuid=entity_uuid(iri), kind=kind, type=k, title=cat.label(iri),
                                        snippet=snippet(redact(cat.description(iri)) or ", ".join(cat.all_names(iri)), 300),
                                        date=cat.date(iri) or None, score=2.0, reason="exact name/alias match", uri=iri)

        # 2) hybrid search in Weaviate (+ reranker)
        async def run(cls: str):
            try:
                return cls, await self._wv_query(cls, query, n, alpha, True)
            except BackendError as e:
                if e.code == "index_error" and "rerank" in e.message.lower():
                    return cls, await self._wv_query(cls, query, n, alpha, False)
                raise

        results = []
        try:
            results = await asyncio.gather(*(run(c) for c in classes))
        except BackendError as e:
            note = f"vector index unavailable ({e.code}); results come from the graph only"
            results = []
            reranked = False
        if not results and not hits:
            for iri in self._lexical(cat, query, classes)[:n]:
                hits[iri] = self._catalog_hit(cat, iri, 0.1, "lexical match in the graph")

        for cls, objs in results:
            for o in objs:
                add = o.get("_additional", {})
                rr_list = add.get("rerank") or []
                rr = rr_list[0]["score"] if rr_list and rr_list[0].get("score") is not None else None
                if rr is None:
                    reranked = False
                hyb = float(add.get("score") or 0)
                score = float(rr) if rr is not None else hyb
                hit = self._wv_hit(cat, cls, o, add, score, query, rr)
                if hit is None:
                    continue
                if type == "event" and hit.kind not in ("event", "talk"):
                    continue
                if type == "talk" and hit.kind != "talk":
                    continue
                key = hit.uri
                if key in hits:
                    if hits[key].score < 2.0 and hits[key].score < score:
                        hits[key] = hit
                    elif hits[key].score >= 2.0 and rr is not None:
                        hits[key].reason += f"; reranker {rr:.2f}"
                    continue
                hits[key] = hit

        # 3) filters
        out = []
        for h in hits.values():
            if (date_from or date_to) and not _date_ok(h.date or "", date_from, date_to):
                continue
            if city and not self._city_ok(cat, h, city):
                continue
            out.append(h)
        out.sort(key=lambda h: -h.score)
        total = len(out)
        page = out[offset: offset + limit]
        return M.SearchResult(query=query, type=type, total=total, offset=offset, results=redact_obj(page, "search"),
                              reranked=reranked and bool(results), note=note)

    def _city_ok(self, cat: Catalog, h: M.SearchHit, city: str) -> bool:
        keys = city_keys(city)
        iris = [h.uri] + [ENT + r.id for r in h.related if not r.id.startswith(("pb", "http"))]
        texts: set[str] = set()
        for iri in iris:
            places = cat.objects(iri, SCHEMA + "location") or ([iri] if cat.kind(iri) == "Place" else [])
            for p in places:
                texts |= cat.cities_of_place(p)
            if not places:
                for parent in cat.objects(iri, *PARENT_P):
                    for p in cat.objects(parent, SCHEMA + "location"):
                        texts |= cat.cities_of_place(p)
        if not texts:
            texts = {fold(h.snippet + " " + h.title)}
        return any(re.search(rf"\b{re.escape(k)}\b", t) for k in keys for t in texts)

    def _lexical(self, cat: Catalog, query: str, classes: list[str]) -> list[str]:
        qt = set(tokens(query))
        if not qt:
            return []
        scored = []
        for iri in set(cat.names) | set(cat.alts):
            if not iri.startswith(ENT) or cat.is_private(iri):
                continue
            is_ev = cat.is_event(iri)
            if is_ev and "PB_EventText" not in classes or (not is_ev and "PB_Entity" not in classes):
                continue
            tt = set(tokens(" ".join(cat.all_names(iri)) + " " + cat.description(iri)))
            sc = len(qt & tt) / len(qt)
            if sc > 0:
                scored.append((sc, iri))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [i for _, i in scored]

    def _catalog_hit(self, cat: Catalog, iri: str, score: float, reason: str) -> M.SearchHit:
        k = cat.kind(iri)
        kind = ("talk" if k == "Talk" else "event") if cat.is_event(iri) else "entity"
        return M.SearchHit(id=short_id(iri), uuid=entity_uuid(iri), kind=kind, type=k, title=cat.label(iri),
                           snippet=snippet(redact(cat.description(iri)), 300), date=cat.date(iri) or None, score=score,
                           reason=reason, uri=iri)

    def _wv_hit(self, cat: Catalog, cls: str, o: dict, add: dict, score: float, query: str, rr) -> Optional[M.SearchHit]:
        uid = add.get("id", "")
        if cls in ("PB_Entity", "PB_EventText"):
            iri = o.get("iri") or ""
            if not iri or cat.is_private(iri):
                return None
            k = o.get("kind") or cat.kind(iri)
            kind = "entity" if cls == "PB_Entity" else ("talk" if k == "Talk" else "event")
            title = o.get("name") or o.get("title") or cat.label(iri)
            body = o.get("description") or o.get("summary") or ""
            if cls == "PB_EventText" and not body:
                body = ", ".join(x for x in [o.get("date"), o.get("location")] if x)
            return M.SearchHit(id=short_id(iri), uuid=uid, kind=kind, type=k, title=title, snippet=snippet(redact(body), 300),
                               date=(o.get("date") or cat.date(iri) or None), score=round(score, 4),
                               reason=self._reason(query, f"{title} {o.get('search_text') or body}", add.get("explainScore"), rr), uri=iri)
        if cls == "PB_DocumentBlock":
            doc = o.get("doc_iri") or ""
            if cat.is_private(doc):
                return None
            related = [cat.ref(doc)] + [cat.ref(r) for r in (o.get("related_iris") or [])[:5] if not cat.is_private(r)]
            content = redact(o.get("content") or "")
            qt = tokens(query)
            # center the snippet on the first matching token
            pos = -1
            fc = content.lower()
            for t in qt:
                pos = fc.find(t)
                if pos >= 0:
                    break
            sn = content[max(0, pos - 80):] if pos > 80 else content
            date = next((r.date for r in related if r.date), None)
            return M.SearchHit(id=uid, uuid=uid, kind="block", type="Document block", title=f"{o.get('doc_title') or cat.label(doc)} — block {o.get('sequence_index', 0)}",
                               snippet=snippet(sn, 300), date=date, score=round(score, 4),
                               reason=self._reason(query, content, add.get("explainScore"), rr), uri=o.get("iri") or "", related=related)
        if cls == "PB_CanonicalQuote":
            src = o.get("source_iri") or ""
            if src and cat.is_private(src):
                return None
            related = ([cat.ref(src)] if src else []) + [cat.ref(s) for s in (o.get("subject_iris") or [])[:5] if not cat.is_private(s)]
            subj = ", ".join(r.name for r in related[1:3])
            title = "Quote" + (f" — {subj}" if subj else "") + (f" ({o.get('source_title')})" if o.get("source_title") else "")
            date = next((r.date for r in related if r.date), None)
            return M.SearchHit(id=compact(o.get("iri") or uid), uuid=uid, kind="quote", type="Quote", title=title,
                               snippet=snippet(redact(o.get("text") or ""), 300), date=date, score=round(score, 4),
                               reason=self._reason(query, o.get("text") or "", add.get("explainScore"), rr), uri=o.get("iri") or "", related=related)
        return None

    # ------------------------------------------------------------------ profile
    async def get_profile(self, id: str, detail: str = "short") -> M.Profile:
        if detail not in ("short", "full"):
            raise ToolFailure("invalid_argument", "detail must be short or full")
        cat = await self.cat()
        iri = await self.resolve(id, cat)
        aliases = sorted({x for x in cat.objects(iri, OWL + "sameAs", SCHEMA + "sameAs") + cat.subjects(iri, OWL + "sameAs", SCHEMA + "sameAs")
                          if x.startswith(ENT) and x != iri and not cat.is_private(x)})
        nodes = [iri] + aliases
        values = " ".join(iri_ref(n) for n in nodes)
        rows = await self.fuseki.select(f"""SELECT ?dir ?p ?o WHERE {{
            {{ VALUES ?e {{ {values} }} ?e ?p ?o BIND("out" AS ?dir) }} UNION
            {{ VALUES ?e {{ {values} }} ?o ?p ?e FILTER(isIRI(?o)) BIND("in" AS ?dir) }} }}""", timeout=20)
        src_rows = await self.fuseki.select(f"""SELECT DISTINCT ?src WHERE {{ VALUES ?e {{ {values} }}
            {{ ?e dcterms:source ?src }} UNION {{ ?fa pb:subject ?e ; dcterms:source ?src }} UNION {{ ?fa pb:object ?e ; dcterms:source ?src }} }} LIMIT 200""", timeout=20)
        types: list[str] = []
        attrs: dict[str, list[str]] = defaultdict(list)
        links: list[str] = []
        rel: dict[str, dict[str, M.RelItem]] = defaultdict(dict)
        for r in rows:
            d, p, o = _val(r, "dir"), _val(r, "p"), r.get("o", {})
            ov, otype = o.get("value", ""), o.get("type")
            if is_tech_predicate(p) or p in FORBIDDEN_PREDICATES:
                continue
            if d == "out" and p == RDF + "type":
                types.append(compact(ov))
                continue
            if otype == "literal" or otype == "typed-literal":
                if p in LITERAL_HIDE:
                    continue
                if cat.literal_is_private(ov):
                    continue
                v = redact(ov, context=f"profile:{short_id(iri)}")
                key = compact(p)
                if v not in attrs[key]:
                    attrs[key].append(v)
                continue
            if otype == "bnode":
                continue
            if d == "in" and (ov.startswith(("https://teamsbalkans.teamof.top/assertion/", "https://teamsbalkans.teamof.top/quote/"))):
                continue
            if cat.is_private(ov) or ov in nodes:
                continue
            if not ov.startswith(("https://teamsbalkans.teamof.top/entity/", "https://teamsbalkans.teamof.top/doc/")):
                if d == "out" and ov.startswith("http") and not ov.startswith(("https://schema.org/", "https://teamsbalkans.teamof.top/")):
                    if ov not in links:
                        links.append(ov)
                elif d == "out" and ov.startswith("https://teamsbalkans.teamof.top/ontology/"):
                    attrs[compact(p)].append(compact(ov))
                continue
            if p in (OWL + "sameAs", SCHEMA + "sameAs"):
                continue
            g = (GROUPS_OUT if d == "out" else GROUPS_IN).get(p, "other")
            if ov not in rel[g]:
                ref = cat.ref(ov)
                rel[g][ov] = M.RelItem(id=ref.id, name=redact(ref.name), type=ref.type, date=ref.date, role=compact(p), direction=d)
        per_group = 50 if detail == "full" else 8
        groups = []
        for g in sorted(rel, key=lambda x: GROUP_ORDER.index(x) if x in GROUP_ORDER else 99):
            items = sorted(rel[g].values(), key=lambda x: (x.date or "", x.name), reverse=True)
            groups.append(M.RelGroup(group=g, title=GROUP_TITLES.get(g, g), total=len(items), items=items[:per_group]))
        timeline = []
        seen = set()
        for g, items in rel.items():
            if g in ("speaking", "participation", "organizing", "events_here", "works", "sponsorship", "affiliations", "sub_events", "part_of"):
                for it in items.values():
                    if it.date and it.id not in seen:
                        seen.add(it.id)
                        timeline.append(M.TimelineItem(date=it.date, what=f"{GROUP_TITLES.get(g, g)}: {it.name}", id=it.id, group=g))
        own = cat.date(iri)
        if own:
            timeline.append(M.TimelineItem(date=own, what="Start date", id=short_id(iri), group="self"))
        timeline.sort(key=lambda t: t.date)
        if detail != "full":
            timeline = timeline[-10:]
        sources = await self._sources([_val(r, "src") for r in src_rows], cat, "dcterms:source / FactAssertion")
        if detail != "full":
            sources = sources[:10]
            keep = {"schema:jobTitle", "schema:startDate", "schema:endDate", "schema:address", "schema:foundingDate",
                    "pb:sessionType", "schema:additionalType", "schema:inLanguage", "pb:country", "pb:roleDescription"}
            attrs = {k: v for k, v in attrs.items() if k in keep}
        desc_all = sorted(cat.descs.get(iri, []), key=lambda x: (len(x[1]) == 0, x[1]))
        description = redact(cat.description(iri))
        if detail == "full" and len(desc_all) > 1:
            others = [redact(t) for t, _ in desc_all if redact(t) != description]
            if others:
                attrs["schema:description (other languages)"] = others
        pri = [t for t in types if t.startswith("schema:")] + [t for t in types if not t.startswith("schema:")]
        name = redact(cat.label(iri))
        return M.Profile(
            id=short_id(iri), iri=iri, uuid=entity_uuid(iri), name=name,
            also_known_as=[redact(n) for n in cat.all_names(iri) if n != name] + [cat.label(a) for a in aliases],
            type=cat.kind(iri), types=list(dict.fromkeys(pri)) if detail == "full" else list(dict.fromkeys(pri))[:3],
            description=description, attributes=dict(attrs), links=links[:30], relations=groups, timeline=timeline,
            sources=sources, aliases=[short_id(a) for a in aliases], resource_uri=f"pb://entity/{short_id(iri)}", detail=detail)

    async def _sources(self, iris: list[str], cat: Catalog, via: str) -> list[M.SourceRef]:
        iris = [i for i in dict.fromkeys(iris) if i and not cat.is_private(i)]
        if not iris:
            return []
        urls: dict[str, str] = {}
        nodes = [i for i in iris if i.startswith("https://teamsbalkans.teamof.top/")]
        if nodes:
            vals = " ".join(iri_ref(i) for i in nodes[:150])
            for r in await self.fuseki.select(f"SELECT ?s ?u WHERE {{ VALUES ?s {{ {vals} }} ?s schema:url|schema:contentUrl|schema:embedUrl ?u }}", timeout=15):
                urls.setdefault(_val(r, "s"), _val(r, "u"))
        out = []
        for i in iris:
            if i.startswith("https://teamsbalkans.teamof.top/"):
                out.append(M.SourceRef(id=short_id(i), name=redact(cat.label(i)), url=redact(urls.get(i)) if urls.get(i) else None, via=via))
            else:
                out.append(M.SourceRef(id=i, name=i, url=i, via=via))
        return out

    # ------------------------------------------------------------------ events
    async def find_events(self, topic: Optional[str] = None, city: Optional[str] = None, organizer: Optional[str] = None,
                          date_from: Optional[str] = None, date_to: Optional[str] = None, limit: int = 20, offset: int = 0,
                          include_talks: bool = True, sort: str = "date_desc") -> M.EventsResult:
        limit = max(1, min(int(limit), 100))
        offset = max(0, int(offset))
        if sort not in ("date_desc", "date_asc", "relevance"):
            raise ToolFailure("invalid_argument", "sort: date_desc | date_asc | relevance")
        date_from, date_to = _check_date(date_from, "date_from"), _check_date(date_to, "date_to")
        cat = await self.cat()
        topic = (topic or "").strip() or None
        organizer = (organizer or "").strip() or None
        city = (city or "").strip() or None
        org_iris: set[str] = set()
        org_f = None
        if organizer:
            try:
                k, v = normalize_id(organizer)
                if k == "iri" and cat.exists(v):
                    org_iris.add(v)
            except InvalidId:
                pass
            org_iris |= set(cat.match_names(organizer))
            org_f = fold(organizer)
        sem: dict[str, float] = {}
        if topic:
            try:
                for o in await self._wv_query("PB_EventText", topic, 80, 0.6, True):
                    rr = (o.get("_additional", {}).get("rerank") or [{}])[0].get("score")
                    if rr is not None and rr >= 0.15:
                        sem[o.get("iri", "")] = float(rr)
            except BackendError:
                pass
        qt = set(tokens(topic)) if topic else set()
        ckeys = city_keys(city) if city else set()
        items = []
        for iri, ts in cat.types.items():
            if not iri.startswith(ENT) or not ts & EVENT_T or ts & SERIES_T or cat.is_private(iri):
                continue
            if not include_talks and ts & TALK_T:
                continue
            start = cat.start.get(iri, "")
            if not _date_ok(start, date_from, date_to):
                continue
            parents = list(dict.fromkeys(cat.objects(iri, *PARENT_P) + cat.subjects(iri, S + "subEvent")))
            locs = cat.objects(iri, S + "location") or [l for p in parents for l in cat.objects(p, S + "location")]
            orgs = cat.objects(iri, S + "organizer") or [o for p in parents for o in cat.objects(p, S + "organizer")]
            why = []
            if city:
                places = set()
                for l in locs:
                    places |= cat.cities_of_place(l)
                if not any(re.search(rf"\b{re.escape(k)}\b", t) for k in ckeys for t in places):
                    continue
                why.append(f"city: {city}")
            if organizer:
                cands = set(orgs) | set(locs) | set(parents)
                hit = bool(cands & org_iris)
                if not hit and org_f:
                    for c in cands:
                        if any(org_f == fold(n) or (len(org_f) > 3 and org_f in fold(n)) for n in cat.all_names(c)):
                            hit = True
                            break
                if not hit:
                    continue
                why.append(f"organizer/venue/series: {organizer}")
            rel = 0.0
            if topic:
                spk = cat.objects(iri, *SPEAKER_P_OUT) + cat.subjects(iri, *SPEAKER_P_IN)
                text = " ".join(cat.all_names(iri) + [cat.description(iri)] + [cat.label(x) for x in spk + parents + cat.objects(iri, S + "about")])
                tt = set(tokens(text))
                lex = len(qt & tt) / len(qt) if qt else 0
                if lex < 0.5 and iri not in sem:
                    continue
                rel = lex + sem.get(iri, 0)
                why.append("topic: " + (f"words {', '.join(sorted(qt & tt))}" if qt & tt else "") + (f" semantic {sem[iri]:.2f}" if iri in sem else ""))
            items.append((iri, start, rel, locs, orgs, parents, "; ".join(why) or "all events"))
        if sort == "relevance" and topic:
            items.sort(key=lambda x: (-x[2], x[1]), reverse=False)
        else:
            items.sort(key=lambda x: x[1] or "", reverse=(sort != "date_asc"))
        total = len(items)
        page = items[offset: offset + limit]
        events = []
        for iri, start, rel, locs, orgs, parents, why in page:
            spk = list(dict.fromkeys(cat.objects(iri, *SPEAKER_P_OUT) + cat.subjects(iri, *SPEAKER_P_IN)))
            city_name = None
            for l in locs:
                for p in cat.objects(l, S + "containedInPlace"):
                    city_name = cat.label(p)
                    break
            events.append(M.EventItem(
                id=short_id(iri), name=redact(cat.label(iri)), type=cat.kind(iri), start=start or None,
                end=cat.end.get(iri) or None, location=cat.ref(locs[0]) if locs else None, city=city_name,
                organizers=[cat.ref(o) for o in orgs[:5]], speakers=[cat.ref(p) for p in spk[:10]],
                part_of=cat.ref(parents[0]) if parents else None, match=why))
        filters = {k: v for k, v in {"topic": topic, "city": city, "organizer": organizer, "date_from": date_from,
                                     "date_to": date_to, "sort": sort}.items() if v}
        return M.EventsResult(total=total, offset=offset, has_more=offset + limit < total, filters=filters, events=events)

    # ------------------------------------------------------------------ connections
    async def connections(self, a: str, b: str, max_hops: int = 3, max_paths: int = 3) -> M.ConnectionsResult:
        max_hops = max(1, min(int(max_hops), 5))
        max_paths = max(1, min(int(max_paths), 10))
        cat = await self.cat()
        ia, ib = await self.resolve(a, cat), await self.resolve(b, cat)
        if ia == ib:
            raise ToolFailure("invalid_argument", "a and b are the same entity")

        def neighbors(n: str):
            for p, o in cat.out.get(n, []):
                if o.startswith(ENT) and not cat.is_private(o):
                    yield o, p, "->"
            for p, s in cat.inc.get(n, []):
                if s.startswith(ENT) and not cat.is_private(s):
                    yield s, p, "<-"

        # BFS with all shortest parents
        dist = {ia: 0}
        parents: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        frontier = [ia]
        found = False
        for depth in range(1, max_hops + 1):
            nxt = []
            for n in frontier:
                # very high-degree hubs (e.g. "Online") are not expanded beyond the endpoints
                if n not in (ia,) and len(cat.out.get(n, [])) + len(cat.inc.get(n, [])) > 400:
                    continue
                for m, p, d in neighbors(n):
                    if m not in dist:
                        dist[m] = depth
                        nxt.append(m)
                    if dist[m] == depth:
                        parents[m].append((n, p, d))
            if ib in dist:
                found = True
                break
            frontier = list(dict.fromkeys(nxt))
            if not frontier:
                break
        paths: list[list[tuple[str, str, str, str]]] = []

        def walk(node: str, acc: list):
            if len(paths) >= max_paths * 4:
                return
            if node == ia:
                paths.append(list(reversed(acc)))
                return
            seen_prev = set()
            for prev, p, d in parents[node]:
                if prev in seen_prev:
                    continue
                seen_prev.add(prev)
                walk(prev, acc + [(prev, p, d, node)])

        if found:
            walk(ib, [])
        # prefer paths through less generic nodes
        def cost(path):
            return sum(len(cat.out.get(s[3], [])) + len(cat.inc.get(s[3], [])) for s in path[:-1])
        paths.sort(key=cost)
        out = []
        for path in paths[:max_paths]:
            steps = [M.PathStep(source=cat.ref(s), predicate=compact(p), direction=d, target=cat.ref(t)) for s, p, d, t in path]
            text = cat.label(path[0][0])
            for s, p, d, t in path:
                text += (f" —{compact(p)}→ " if d == "->" else f" ←{compact(p)}— ") + cat.label(t)
            out.append(M.ConnectionPath(hops=len(path), steps=steps, text=redact(text)))
        note = None if out else f"no path of length <= {max_hops} found; increase max_hops (up to 5)"
        return M.ConnectionsResult(a=cat.ref(ia), b=cat.ref(ib), found=bool(out), max_hops=max_hops, paths=out, note=note)

    # ------------------------------------------------------------------ talk
    async def get_talk(self, id: str, transcript_offset: int = 0, transcript_blocks: int = 20) -> M.Talk:
        cat = await self.cat()
        iri = await self.resolve(id, cat)
        if not cat.is_event(iri):
            raise ToolFailure("invalid_argument", f"{short_id(iri)} is a {cat.kind(iri)}, not a talk/event",
                              "use get_profile for people and organizations; find talks with search(type='talk')")
        transcript_offset = max(0, int(transcript_offset))
        transcript_blocks = max(0, min(int(transcript_blocks), 100))
        rows = await self.fuseki.select(f"""SELECT ?p ?o WHERE {{ {iri_ref(iri)} ?p ?o
            FILTER(?p IN (schema:inLanguage, schema:url, schema:sameAs, schema:duration, pb:sessionType, pb:timeSlot)) }}""", timeout=15)
        langs, links = [], []
        for r in rows:
            p, o = _val(r, "p"), _val(r, "o")
            if p.endswith("inLanguage"):
                langs.append(o)
            elif r["o"]["type"] == "uri":
                links.append(o)
        spk = list(dict.fromkeys(cat.objects(iri, *SPEAKER_P_OUT) + cat.subjects(iri, *SPEAKER_P_IN)))
        mods = cat.objects(iri, O + "moderator")
        parents = list(dict.fromkeys(cat.objects(iri, *PARENT_P) + cat.subjects(iri, S + "subEvent")))
        subs = list(dict.fromkeys(cat.objects(iri, S + "subEvent") + cat.subjects(iri, *PARENT_P)))
        videos = list(dict.fromkeys(cat.objects(iri, S + "video", S + "recordedIn") + cat.subjects(iri, S + "recordedAt")))
        docs = list(dict.fromkeys(cat.objects(iri, DCT + "source", O + "hasDocument", O + "recording") + cat.subjects(iri, S + "about")))
        docs = [d for d in docs if not cat.is_private(d)]
        text_sources = [x for x in videos + docs if not cat.is_private(x)]
        transcript, total_blocks = [], 0
        if text_sources:
            vals = " ".join(iri_ref(x) for x in text_sources[:40])
            brs = await self.fuseki.select(f"""SELECT ?doc ?seq ?t WHERE {{ VALUES ?doc {{ {vals} }}
                ?doc pb:hasVectorBlock ?b . ?b schema:text ?t . OPTIONAL {{ ?b pb:sequenceIndex ?seq }}
                OPTIONAL {{ ?b pb:isDeleted ?del }} FILTER(!BOUND(?del) || STR(?del) != "true") }}""", timeout=20)
            order = {x: i for i, x in enumerate(text_sources)}
            blocks = sorted(brs, key=lambda r: (order.get(_val(r, "doc"), 99), int(float(_val(r, "seq") or 0))))
            total_blocks = len(blocks)
            for r in blocks[transcript_offset: transcript_offset + transcript_blocks]:
                d = _val(r, "doc")
                transcript.append(M.TranscriptBlock(source_id=short_id(d), source_name=redact(cat.label(d)),
                                                    seq=int(float(_val(r, "seq") or 0)), text=redact(_val(r, "t"), context=f"talk:{short_id(iri)}")))
        quotes: list[M.QuoteItem] = []
        qvals = " ".join(iri_ref(x) for x in [iri] + docs[:30])
        qrows = await self.fuseki.select(f"""SELECT DISTINCT ?t ?src WHERE {{
            {{ ?fa pb:subject {iri_ref(iri)} ; pb:hasEvidenceQuote ?occ . ?occ pb:exactText ?t . OPTIONAL {{ ?occ dcterms:source ?src }} }}
            UNION {{ VALUES ?src {{ {qvals} }} ?occ dcterms:source ?src ; pb:hasCanonicalQuote ?q . ?q pb:canonicalText ?t }} }} LIMIT 200""", timeout=20)
        seenq = set()
        for r in qrows:
            t = redact(_val(r, "t"))
            key = fold(t)[:120]
            if not t or key in seenq or (len(t) < 50 and len(t.split()) < 8):
                continue
            if cat.literal_is_private(t):
                continue
            seenq.add(key)
            src = _val(r, "src")
            quotes.append(M.QuoteItem(text=snippet(t, 1200), source_id=short_id(src) if src else None,
                                      source_name=redact(cat.label(src)) if src else None))
            if len(quotes) >= 15:
                break
        name = redact(cat.label(iri))
        return M.Talk(
            id=short_id(iri), iri=iri, name=name, also_known_as=[redact(n) for n in cat.all_names(iri) if n != name],
            type=cat.kind(iri), start=cat.start.get(iri) or None, end=cat.end.get(iri) or None,
            description=redact(cat.description(iri)), language=langs, speakers=[cat.ref(p) for p in spk if p not in mods],
            moderators=[cat.ref(p) for p in mods], event=[cat.ref(p) for p in parents], sub_talks=[cat.ref(s) for s in sorted(subs, key=lambda x: cat.start.get(x, ""))],
            location=[cat.ref(l) for l in cat.objects(iri, S + "location")], organizers=[cat.ref(o) for o in cat.objects(iri, S + "organizer")],
            topics=[cat.ref(t) for t in cat.objects(iri, S + "about")], videos=[cat.ref(v) for v in videos],
            documents=await self._sources(docs, cat, "dcterms:source / pb:hasDocument"), links=[redact(l) for l in links],
            transcript=transcript, transcript_total_blocks=total_blocks, transcript_offset=transcript_offset, quotes=quotes)

    # ------------------------------------------------------------------ ask
    async def ask(self, question: str, max_sources: int = 8, lang: Optional[str] = None) -> M.AskResult:
        question = (question or "").strip()
        if not question:
            raise ToolFailure("invalid_argument", "question is empty")
        max_sources = max(3, min(int(max_sources), 12))
        cat = await self.cat()
        sr = await self.search(question, "all", limit=max_sources)
        if not sr.results:
            lg = (lang or "").strip().lower() or detect_language(question)
            return M.AskResult(question=question, answer=NO_DATA.get(lg, NO_DATA["en"]), claims=[], sources=[],
                               model=self.s.llm_model, dropped_claims=0, language=lg)
        srcs: list[tuple[str, M.Ref, str]] = []
        for h in sr.results:
            if h.kind in ("entity", "event", "talk"):
                iri = h.uri
                facts = [f"{h.type}: {h.title}"]
                if cat.date(iri):
                    facts.append(f"date: {cat.start.get(iri)}" + (f" — {cat.end.get(iri)}" if cat.end.get(iri) else ""))
                for lab, preds in (("location", [S + "location"]), ("organizer", [S + "organizer"]),
                                   ("speakers", SPEAKER_P_OUT), ("part of", PARENT_P), ("works for", [S + "worksFor", S + "affiliation"]),
                                   ("manufacturer", [S + "manufacturer"])):
                    vals = [cat.label(x) for x in cat.objects(iri, *preds)]
                    if vals:
                        facts.append(f"{lab}: {', '.join(dict.fromkeys(vals))}")
                talks = cat.subjects(iri, *SPEAKER_P_OUT) + cat.objects(iri, *SPEAKER_P_IN)
                if talks:
                    facts.append("talks: " + "; ".join(f"{cat.label(t)} ({cat.date(t)})" for t in list(dict.fromkeys(talks))[:8]))
                ev_here = cat.subjects(iri, S + "organizer", S + "location")
                if ev_here:
                    recent = sorted(set(ev_here), key=lambda x: cat.date(x), reverse=True)[:5]
                    facts.append("events: " + "; ".join(f"{cat.label(t)} ({cat.date(t)}, id {short_id(t)})" for t in recent))
                desc = cat.description(iri)
                if desc:
                    facts.append("description: " + snippet(desc, 500))
                text = " | ".join(facts)
                ref = M.Ref(id=h.id, name=h.title, type=h.type, date=h.date)
            else:
                text = f"{h.title}: {h.snippet}"
                ref = M.Ref(id=h.id, name=h.title, type=h.type, date=h.date)
            srcs.append((f"S{len(srcs) + 1}", ref, redact(text)))
        ctx = "\n".join(f"[{tag}] (id={ref.id}) {txt}" for tag, ref, txt in srcs)
        lang = (lang or "").strip().lower() or detect_language(question)
        task = build_ask_prompt(question, ctx, lang)
        q = (f'{{Get{{PB_Entity(limit:1){{name _additional{{generate(groupedResult:{{task:{gql_str(task)}, properties:["name"]}})'
             f'{{groupedResult error}}}}}}}}}}')
        try:
            d = await self.weaviate.graphql(q, timeout=120)
            objs = d.get("Get", {}).get("PB_Entity") or []
            gen = (objs[0].get("_additional") or {}).get("generate") if objs else None
            if not gen or gen.get("error") or not gen.get("groupedResult"):
                raise ToolFailure("llm_unavailable", "the LLM returned no answer" + (f" ({str(gen.get('error'))[:200]})" if gen and gen.get("error") else ""),
                                  "use search / get_profile meanwhile")
            raw = gen["groupedResult"]
        except BackendError as e:
            raise ToolFailure("llm_unavailable", f"LLM unavailable ({e.code})", "use search / get_profile meanwhile")
        m = re.search(r"\{[\s\S]*\}", raw)
        try:
            data = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            data = {}
        tags = {tag: ref for tag, ref, _ in srcs}
        claims, dropped = [], 0
        for c in data.get("claims", []) if isinstance(data, dict) else []:
            text = redact(str(c.get("text", "")).strip())
            refs = [tags[t] for t in (c.get("sources") or []) if t in tags]
            if not text:
                continue
            if not refs:
                if not c.get("sources") and (any(w in text.lower() for w in NO_DATA_MARKERS) or len(data.get("claims", [])) == 1):
                    claims.append(M.Claim(text=text, sources=[]))
                else:
                    dropped += 1
                continue
            claims.append(M.Claim(text=text, sources=refs))
        if not claims:
            raise ToolFailure("llm_unavailable", "the LLM answer had no verifiable source references", "use search / get_profile")
        answer = " ".join(c.text + (" [" + ", ".join(r.id for r in c.sources) + "]" if c.sources else "") for c in claims)
        used = list({r.id: r for c in claims for r in c.sources}.values())
        return M.AskResult(question=question, answer=answer, claims=claims, sources=used, model=self.s.llm_model, dropped_claims=dropped,
                           language=lang)

    # ------------------------------------------------------------------ sparql
    async def query_sparql(self, query: str, limit: int = 100) -> M.SparqlResult:
        cat = await self.cat()
        bare = re.sub(r'"(?:[^"\\]|\\.)*"', '""', query or "")
        for p in FORBIDDEN_PREDICATES | {SCHEMA + "EmailMessage"}:
            local = p.rsplit("/", 1)[-1]
            if re.search(rf"(schema:|{re.escape(SCHEMA)}){local}\b", bare) or p in bare:
                raise ToolFailure("forbidden", f"{compact(p)} is private data (emails/contacts) and is not available through MCP")
        try:
            g = guard(query, limit, self.s.sparql_max_rows)
        except SparqlRejected as e:
            raise ToolFailure(e.code, e.message, "example: SELECT ?e ?n WHERE { ?e a schema:Event ; schema:name ?n } LIMIT 10")
        # query-level privacy: the query runs against the public view (private triples are not loaded at all)
        try:
            await self.public.ensure(cat, self.fuseki, FORBIDDEN_PREDICATES, PRIVATE_T)
        except BackendError as e:
            raise ToolFailure(e.code, e.message, "the graph is temporarily unavailable, retry later")
        try:
            data = await self.public.query(g.text, g.form, float(self.s.sparql_timeout_s))
        except PublicGraphError as e:
            raise ToolFailure(e.code, e.message, "check the syntax; prefixes pbe:, pb:, schema:, dcterms: are added automatically")
        if g.form == "ASK":
            return M.SparqlResult(form="ASK", boolean=bool(data.get("boolean")), row_count=1)
        if g.form == "SELECT":
            vars_ = data.get("head", {}).get("vars", [])
            rows, filtered, size = [], 0, 0
            truncated = False
            for b in data.get("results", {}).get("bindings", []):
                bad = False
                row: dict[str, Optional[str]] = {}
                for v in vars_:
                    c = b.get(v)
                    if not c:
                        row[v] = None
                        continue
                    val = c["value"]
                    if c["type"] == "uri":
                        if cat.is_private(val) or val in FORBIDDEN_PREDICATES:
                            bad = True
                            break
                        row[v] = compact(val)
                    else:
                        if cat.literal_is_private(val):
                            bad = True
                            break
                        row[v] = redact(val, context="sparql")
                if bad:
                    filtered += 1
                    continue
                size += len(json.dumps(row, ensure_ascii=False))
                if size > 1_000_000:
                    truncated = True
                    break
                rows.append(row)
            if g.applied_limit and len(rows) + filtered >= g.applied_limit:
                truncated = True
            return M.SparqlResult(form="SELECT", variables=vars_, rows=rows, row_count=len(rows), truncated=truncated,
                                  applied_limit=g.applied_limit, filtered_private=filtered)
        # CONSTRUCT / DESCRIBE
        src = Graph()
        try:
            src.parse(data=data, format="nt")
        except Exception:
            raise ToolFailure("backend_error", "could not parse the graph response")
        out = Graph()
        for p, ns in PREFIXES.items():
            out.bind(p, ns, override=True, replace=True)
        filtered = 0
        cap = self.s.sparql_max_rows * 5
        n = 0
        for s, p, o in src:
            if cat.is_private(str(s)) or str(p) in FORBIDDEN_PREDICATES or (isinstance(o, URIRef) and cat.is_private(str(o))) or (
                    isinstance(o, Literal) and cat.literal_is_private(str(o))):
                filtered += 1
                continue
            if isinstance(o, Literal):
                o = Literal(redact(str(o)), lang=o.language, datatype=o.datatype if not o.language else None)
            out.add((s, p, o))
            n += 1
            if n >= cap:
                break
        ttl = out.serialize(format="turtle")
        # drop prefixes that are not used in the body
        lines = ttl.splitlines()
        body = "\n".join(l for l in lines if not l.startswith("@prefix"))
        used = [l for l in lines if l.startswith("@prefix") and re.search(rf"(?<![\w]){re.escape(l.split()[1])}", body)]
        ttl = "\n".join(used + ([""] if used else []) + [body.strip()]) + "\n"
        return M.SparqlResult(form=g.form, turtle=ttl, row_count=n, truncated=n >= cap, applied_limit=g.applied_limit, filtered_private=filtered)

    # ------------------------------------------------------------------ health
    async def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": "ok"}
        try:
            out["fuseki"] = {"ok": True, "triples": await self.fuseki.ping()}
        except Exception as e:
            out["fuseki"] = {"ok": False, "error": type(e).__name__}
            out["status"] = "degraded"
        try:
            counts = {}
            for c in ("PB_Entity", "PB_EventText", "PB_DocumentBlock", "PB_CanonicalQuote"):
                try:
                    counts[c] = await self.weaviate.count(c)
                except Exception:
                    counts[c] = None
            out["weaviate"] = {"ok": all(v is not None for v in counts.values()), "classes": counts}
            if not out["weaviate"]["ok"]:
                out["status"] = "degraded"
        except Exception as e:
            out["weaviate"] = {"ok": False, "error": type(e).__name__}
            out["status"] = "degraded"
        out["sparql_public_view"] = {"loaded": self.public.built_at > 0, "triples": self.public.triples,
                                     "private_dropped": self.public.dropped}
        c = self.catalog.loaded
        out["catalog"] = {"loaded": bool(c), "nodes": len(c.types) if c else 0, "age_s": int(__import__("time").time() - c.loaded_at) if c else None}
        return out
