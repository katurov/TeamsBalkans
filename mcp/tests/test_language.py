"""Language rules: English self-documentation; ask answers in the language of the question (no network)."""
import asyncio
import json
import re

import pytest

import pb_mcp.server as srv
from pb_mcp.service import NO_DATA, build_ask_prompt, detect_language

CYR = re.compile(r"[\u0400-\u04ff]")


@pytest.mark.parametrize("q,lang", [
    ("Кто выступал на Startit AI Hub в ноябре 2026?", "ru"),
    ("Какие воркшопы по взлому прошивок проходили в Белграде?", "ru"),
    ("Who spoke at Startit AI Hub in November 2026?", "en"),
    ("When and where is GITEX AI Belgrade 2027?", "en"),
    ("Ko je govorio na Startit AI Hub u novembru 2026?", "sr"),
    ("Koji događaji su održani u Novom Sadu?", "sr"),
    ("Ко је говорио на Startit AI Hub у новембру 2026?", "sr"),
    ("Где ће бити одржан GITEX AI Belgrade 2027?", "sr"),
])
def test_detect_language(q, lang):
    assert detect_language(q) == lang


@pytest.mark.parametrize("q,expect", [
    ("Кто выступал на Startit AI Hub?", "in Russian"),
    ("Who spoke at Startit AI Hub?", "in English"),
    ("Ko je govorio na Startit AI Hub?", "in Serbian (Latin script)"),
    ("Ко је говорио на Startit AI Hub?", "in Serbian (Cyrillic script)"),
])
def test_ask_prompt_enforces_question_language(q, expect):
    p = build_ask_prompt(q, "[S1] (id=x) fact", detect_language(q))
    assert expect in p and "even when the sources are in other languages" in p
    assert p.rstrip().endswith("[S1] (id=x) fact") and f"Question: {q}" in p
    assert not CYR.search(p.replace(q, ""))  # the instructions themselves are English


def test_ask_prompt_explicit_and_unknown_lang():
    assert "in German" in build_ask_prompt("Wer?", "", "de")
    assert "same language as the question" in build_ask_prompt("???", "", "")


def test_no_data_answer_localized():
    assert CYR.search(NO_DATA["ru"]) and not CYR.search(NO_DATA["en"]) and "nema podataka" in NO_DATA["sr"]


def test_ask_passes_language_to_llm(monkeypatch):
    """End to end inside the service with a fake search + LLM: the task sent to the LLM carries the language rule."""
    from pb_mcp import models as M
    from pb_mcp.catalog import Catalog
    seen = {}

    async def cat():
        return Catalog()

    async def search(question, type, limit=10):
        return M.SearchResult(query=question, type="all", total=1, offset=0, reranked=False, results=[M.SearchHit(
            id="talk_x", uuid="u", kind="block", type="Document block", title="Talk X", snippet="Пример текста", score=1.0,
            reason="r", uri="https://teamsbalkans.teamof.top/doc/x")])

    async def graphql(q, timeout=60):
        seen["q"] = q
        return {"Get": {"PB_Entity": [{"_additional": {"generate": {"groupedResult": json.dumps(
            {"claims": [{"text": "Talk X was given.", "sources": ["S1"]}]}), "error": None}}}]}}

    monkeypatch.setattr(srv.svc, "cat", cat)
    monkeypatch.setattr(srv.svc, "search", search)
    monkeypatch.setattr(srv.svc.weaviate, "graphql", graphql)
    r = asyncio.run(srv.svc.ask("Who gave Talk X?"))
    assert r.language == "en" and "in English" in seen["q"] and r.claims[0].sources[0].id == "talk_x"
    r = asyncio.run(srv.svc.ask("Who gave Talk X?", lang="sr"))
    assert r.language == "sr" and "in Serbian" in seen["q"]


# ---------------------------------------------------------------- self-documentation is English
def _ascii_except_examples(text: str) -> bool:
    """Cyrillic is allowed only inside quoted examples ('...')."""
    return not CYR.search(re.sub(r"'[^']*'", "", text or ""))


def test_tools_documented_in_english():
    tools = asyncio.run(srv.mcp.list_tools())
    for t in tools:
        assert _ascii_except_examples(t.title) and _ascii_except_examples(t.description), t.name
        for name, prop in t.inputSchema["properties"].items():
            desc = prop.get("description", "").replace("Београд/Белград", "")  # spelling variants are the point there
            assert _ascii_except_examples(desc), f"{t.name}.{name}"
            assert not CYR.search(json.dumps({k: v for k, v in prop.items() if k != "description"}, ensure_ascii=False))
        assert not CYR.search(json.dumps(t.outputSchema, ensure_ascii=False)), t.name
    ask = next(t for t in tools if t.name == "ask")
    assert "lang" in ask.inputSchema["properties"] and "lang" not in ask.inputSchema.get("required", [])


def test_instructions_prompts_resource_in_english():
    ins = srv.mcp.instructions
    assert not CYR.search(ins)
    assert "language of the user's question" in ins and "original language" in ins and "cite the ids" in ins.lower()
    for p in asyncio.run(srv.mcp.list_prompts()):
        assert not CYR.search((p.title or "") + (p.description or "")), p.name
    assert not CYR.search(srv.meeting_dossier("X") + srv.events_digest() + srv.who_works_on("Y"))
    for t in asyncio.run(srv.mcp.list_resource_templates()):
        assert not CYR.search((t.title or "") + (t.description or ""))


def test_errors_in_english():
    from pb_mcp.service import ToolFailure
    from pb_mcp.ns import InvalidId
    e = srv._fail(ToolFailure("not_found", "x not found", "use search", ["a"]))
    assert str(e) == "not_found: x not found Did you mean: a. Hint: use search"
    assert not CYR.search(str(srv._fail(InvalidId("bad"))))
