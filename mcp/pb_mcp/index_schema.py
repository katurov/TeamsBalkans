"""Weaviate class definitions for the PB_* index (text2vec-openai via local OpenRouter gateway)."""
from __future__ import annotations

from .config import Settings

PB_CLASSES = ("PB_Entity", "PB_EventText", "PB_DocumentBlock", "PB_CanonicalQuote")

SKIP = {"text2vec-openai": {"skip": True, "vectorizePropertyName": False}}
VEC = {"text2vec-openai": {"skip": False, "vectorizePropertyName": False}}


def _p(name: str, dt: str = "text", tok: str | None = None, vec: bool = False, desc: str = "") -> dict:
    d = {"name": name, "dataType": [dt], "moduleConfig": VEC if vec else SKIP}
    if tok and dt in ("text", "text[]"):
        d["tokenization"] = tok
    if desc:
        d["description"] = desc
    return d


def class_defs(s: Settings) -> list[dict]:
    def base(name: str, desc: str, props: list[dict]) -> dict:
        return {
            "class": name,
            "description": desc,
            "vectorConfig": {
                "default": {
                    "vectorizer": {"text2vec-openai": {"baseURL": s.gateway_url, "model": s.embed_model,
                                                       "vectorizeClassName": False}},
                    "vectorIndexType": "hnsw",
                    "vectorIndexConfig": {"distance": "cosine"},
                }
            },
            "moduleConfig": {
                "reranker-cohere": {"baseURL": s.gateway_url, "model": s.rerank_model},
                "generative-openai": {"baseURL": s.gateway_url, "model": s.llm_model},
            },
            "invertedIndexConfig": {"bm25": {"b": 0.75, "k1": 1.2}, "stopwords": {"preset": "none"}},
            "properties": props,
        }

    common = [_p("iri", tok="field"), _p("slug", tok="field"), _p("kind", tok="field")]
    return [
        base("PB_Entity", "PeopleBalkans entities (people, organisations, places, products, series, documents)", common + [
            _p("name"), _p("alt_names", "text[]"), _p("description"), _p("job_titles", "text[]"),
            _p("affiliations", "text[]"), _p("city"), _p("search_text", vec=True),
        ]),
        base("PB_EventText", "PeopleBalkans events and talks", common + [
            _p("title"), _p("alt_titles", "text[]"), _p("date", tok="field"), _p("end_date", tok="field"),
            _p("location"), _p("city"), _p("organizers", "text[]"), _p("speakers", "text[]"), _p("parent"),
            _p("summary"), _p("search_text", vec=True),
        ]),
        base("PB_DocumentBlock", "Text blocks of documents and video transcripts (ont:hasVectorBlock / schema:text)", [
            _p("iri", tok="field"), _p("doc_iri", tok="field"), _p("doc_slug", tok="field"), _p("doc_title"),
            _p("related_iris", "text[]", tok="field"), _p("sequence_index", "int"), _p("content"), _p("search_text", vec=True),
        ]),
        base("PB_CanonicalQuote", "Canonical quotes with their source document and fact subjects", [
            _p("iri", tok="field"), _p("text"), _p("source_iri", tok="field"), _p("source_title"),
            _p("subject_iris", "text[]", tok="field"), _p("subject_titles", "text[]"), _p("search_text", vec=True),
        ]),
    ]
