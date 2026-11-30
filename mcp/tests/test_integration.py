"""Live tests against Fuseki /PeopleBalkans and Weaviate PB_* (run on the server inside the container)."""
import json
import random

import re

import pytest

from pb_mcp.redact import contains_pii
from pb_mcp.service import ToolFailure

pytestmark = pytest.mark.live


def dump(m) -> str:
    return json.dumps(m.model_dump(), ensure_ascii=False)


async def test_graph_loaded(svc):
    assert await svc.fuseki.ping() >= 44995  # grows as the graph is updated


async def test_index_classes(svc):
    for c in ("PB_Entity", "PB_EventText", "PB_DocumentBlock", "PB_CanonicalQuote"):
        assert await svc.weaviate.count(c) > 50, c


async def test_exact_name_first(svc):
    for q, want in [("Павел Катуров", "person_pavel_katurov"), ("Pavel Katurov", "person_pavel_katurov"),
                    ("Startit", "org_startit")]:
        r = await svc.search(q, "entity", limit=5)
        assert r.results[0].id == want, (q, [h.id for h in r.results])
        assert "exact name" in r.results[0].reason


async def test_search_validation(svc):
    with pytest.raises(ToolFailure) as e:
        await svc.search("x", "bogus")
    assert e.value.code == "invalid_argument"
    with pytest.raises(ToolFailure):
        await svc.search("   ")
    r = await svc.search("AI", limit=1000)
    assert len(r.results) <= 50


async def test_search_has_reasons(svc):
    r = await svc.search("взлом прошивок", limit=5)
    assert r.results and all(h.reason for h in r.results)


@pytest.mark.parametrize("q", ["wrote:", "@gmail.com", "+381", "t.me", "PIN", "zoom", "tyvm", "telefon", "email"])
async def test_no_pii_in_search(svc, q):
    r = await svc.search(q, "all", limit=50)
    for h in r.results:
        assert not contains_pii(h.snippet + " " + h.title), (q, h.id, h.snippet)


async def test_profile_forms_equal(svc):
    a = await svc.get_profile("person_pavel_katurov")
    b = await svc.get_profile("https://teamsbalkans.teamof.top/entity/person_pavel_katurov")
    c = await svc.get_profile("pbe:person_pavel_katurov")
    d = await svc.get_profile("c56dde67-abe1-51ed-b864-48fabff15f38")
    assert a.id == b.id == c.id == d.id == "person_pavel_katurov"


async def test_profile_both_directions_and_no_tech(svc):
    p = await svc.get_profile("person_pavel_katurov", "full")
    groups = {g.group: g for g in p.relations}
    assert groups["speaking"].total >= 8
    assert "participation" in groups
    assert not any(k in p.attributes for k in ("pb:uuid", "schema:identifier", "pb:version", "pb:isDeleted"))
    assert p.type == "Person"
    ids = {i.id for g in p.relations for i in g.items}
    assert {"talk_2025_08_16_katurov", "talk_chetvertoe_evolyutsionnoe_izmenenie"} <= ids


async def test_place_events_here(svc):
    p = await svc.get_profile("loc_startit_novi_sad", "full")
    g = {g.group: g for g in p.relations}
    assert g["events_here"].total >= 20


async def test_profile_errors(svc):
    with pytest.raises(ToolFailure) as e:
        await svc.get_profile('x> ?p ?o } ; DROP ALL ; SELECT * {<a')
    assert e.value.code == "invalid_argument"
    with pytest.raises(ToolFailure) as e:
        await svc.get_profile("person_pavel_katurovv")
    assert e.value.code == "not_found" and "person_pavel_katurov" in e.value.candidates
    with pytest.raises(ToolFailure) as e:
        await svc.get_profile("https://teamsbalkans.teamof.top/doc/email_7")
    assert e.value.code == "not_found"


async def test_random_profiles_no_pii(svc):
    cat = await svc.cat()
    ents = sorted(i for i in cat.names if i.startswith("https://teamsbalkans.teamof.top/entity/") and not cat.is_private(i))
    random.seed(7)
    for iri in random.sample(ents, 60):
        p = await svc.get_profile(iri, "full")
        assert not contains_pii(dump(p)), iri


async def test_ue_events_no_pii(svc):
    cat = await svc.cat()
    for iri in [i for i in cat.types if "/entity/event_ue_" in i][:40]:
        assert not contains_pii(dump(await svc.get_profile(iri, "full")))
        assert not contains_pii(dump(await svc.get_talk(iri)))


async def test_find_events_filters(svc):
    r = await svc.find_events(organizer="Startit AI Hub", date_from="2026-10-01", limit=10)
    assert r.events and all(e.start[:10] >= "2026-10-01" for e in r.events)
    assert "event_2026_11_04_ai_hub_meetup_42_ai_vs_technical_debt_pt2" in [e.id for e in r.events]
    r2 = await svc.find_events(city="Novi Sad", limit=100)
    assert r2.total > 10
    with pytest.raises(ToolFailure):
        await svc.find_events(date_from="29.11.2026")


async def test_connections(svc):
    r = await svc.connections("person_pavel_katurov", "org_startit")
    assert r.found and 1 <= r.paths[0].hops <= 3
    assert r.paths[0].steps[0].source.id == "person_pavel_katurov"
    assert r.paths[0].steps[-1].target.id == "org_startit"


async def test_get_talk(svc):
    t = await svc.get_talk("talk_2025_08_16_katurov")
    assert "person_pavel_katurov" in [s.id for s in t.speakers]
    with pytest.raises(ToolFailure) as e:
        await svc.get_talk("person_pavel_katurov")
    assert e.value.code == "invalid_argument"


async def test_sparql_rules(svc):
    r = await svc.query_sparql('SELECT ?s WHERE {?s schema:name ?n FILTER(CONTAINS(LCASE(?n),"delete"))}')
    assert r.form == "SELECT"
    for q in ["INSERT DATA { <urn:a> <urn:b> <urn:c> }", "DELETE WHERE { ?s ?p ?o }", "LOAD <http://example.com/x>",
              "SELECT * WHERE { SERVICE <http://example.com/sparql> { ?s ?p ?o } }",
              "SELECT ?b WHERE {?s <https://schema.org/articleBody> ?b}", "SELECT ?e WHERE {?s schema:email ?e}"]:
        with pytest.raises(ToolFailure) as e:
            await svc.query_sparql(q)
        assert e.value.code in ("forbidden", "invalid_query"), q
    r = await svc.query_sparql("SELECT * WHERE {?s ?p ?o}", limit=1000)
    assert r.row_count <= 1000 and r.truncated
    r = await svc.query_sparql("ASK { ?s ?p ?o }")
    assert r.boolean is True
    r = await svc.query_sparql("CONSTRUCT { ?s schema:name ?n } WHERE { ?s a schema:Person ; schema:name ?n } LIMIT 2")
    assert r.turtle and "schema:name" in r.turtle and "ns1:" not in r.turtle
    with pytest.raises(ToolFailure) as e:
        await svc.query_sparql("SELECT ?s ?p ?o WHERE { ?s a schema:EmailMessage ; ?p ?o }", limit=50)
    assert e.value.code == "forbidden"
    # generic scan: email documents are filtered out of the rows
    r = await svc.query_sparql("SELECT ?s ?p ?o WHERE { ?s ?p ?o FILTER(STRSTARTS(STR(?s), \"https://teamsbalkans.teamof.top/doc/email_\")) }", limit=100)
    cat = await svc.cat()
    from pb_mcp.ns import PREFIXES
    full = lambda c: PREFIXES[c.split(":", 1)[0]] + c.split(":", 1)[1] if ":" in c and c.split(":", 1)[0] in PREFIXES else c
    assert not any(cat.is_private(full(row["s"])) for row in r.rows)  # EmailMessage resources are not in the view
    assert r.filtered_private == 0


async def test_sparql_generic_scan_hides_email_bodies(svc):
    r = await svc.query_sparql("SELECT ?o WHERE { ?s ?p ?o FILTER(isLiteral(?o) && STRLEN(?o) > 200) }", limit=1000)
    assert not any(contains_pii(v or "") for row in r.rows for v in row.values())


async def test_sparql_public_view_bypass_attempts(svc):
    """Live graph: private predicates/resources are invisible to variable predicates, paths, FILTERs, DESCRIBE..."""
    import re
    from pb_mcp.catalog import FORBIDDEN_PREDICATES
    cat = await svc.cat()
    some_private = sorted(cat.private)[:3]
    r = await svc.query_sparql("SELECT DISTINCT ?p WHERE { ?s ?p ?o }", limit=1000)
    preds = {row["p"] for row in r.rows}
    assert not {p.replace("https://schema.org/", "schema:") for p in FORBIDDEN_PREDICATES} & preds
    r = await svc.query_sparql('SELECT ?s WHERE { ?s a ?t FILTER(STRENDS(STR(?t), "EmailMessage")) }', limit=10)
    assert r.row_count == 0
    for iri in some_private:
        assert (await svc.query_sparql(f"ASK {{ {{ <{iri}> ?p ?o }} UNION {{ ?s ?p <{iri}> }} }}")).boolean is False
        r = await svc.query_sparql(f"DESCRIBE <{iri}>")
        assert r.row_count == 0
        r = await svc.query_sparql(f"SELECT ?p ?o WHERE {{ VALUES ?s {{ <{iri}> }} ?s (!<urn:x:none>)* ?o . ?o ?p ?x }}", limit=50)
        assert r.row_count == 0
    r = await svc.query_sparql("SELECT ?o WHERE { { SELECT ?o WHERE { ?s ?p ?o FILTER(isLiteral(?o)) } } FILTER(regex(str(?o), '@')) }", limit=1000)
    assert not any(re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", v or "") and "[email" not in (v or "") for row in r.rows for v in row.values())


@pytest.mark.llm
@pytest.mark.parametrize("q,check", [
    ("Когда и где пройдёт GITEX AI Belgrade 2027?", lambda t: re.search(r"[а-яё]", t, re.I) and not re.search(r"[ђћџљњ]", t)),
    ("When and where will GITEX AI Belgrade 2027 take place?", lambda t: not re.search(r"[а-яё]", t, re.I) and re.search(r"\b(the|in|will|is|takes?)\b", t, re.I)),
    ("Kada i gde će se održati GITEX AI Belgrade 2027?", lambda t: not re.search(r"[а-яё]", t, re.I) and re.search(r"\b(će|u|se|održa\w*|biti|je)\b", t, re.I)),
])
async def test_ask_answers_in_question_language(svc, q, check):
    r = await svc.ask(q)
    assert check(r.answer), (q, r.answer[:300])


@pytest.mark.llm
async def test_ask_cites_sources(svc):
    r = await svc.ask("Когда и где пройдёт GITEX AI Belgrade 2027?")
    assert r.claims and all(c.sources for c in r.claims if c.sources is not None)
    assert "event_2027_05_gitex_ai_serbia" in r.answer or any(s.id == "event_2027_05_gitex_ai_serbia" for s in r.sources)


async def test_live_server_requires_token():
    """The running container (network_mode: host) must reject unauthenticated MCP calls."""
    import os
    import httpx
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    hdr = {"Accept": "application/json, text/event-stream"}
    async with httpx.AsyncClient(timeout=15) as c:
        try:
            r = await c.post("http://127.0.0.1:7353/mcp", json=body, headers=hdr)
        except httpx.ConnectError:
            pytest.skip("server not running")
        assert r.status_code == 401
        assert (await c.get("http://127.0.0.1:7353/health")).status_code == 200
        tok = os.environ.get("PB_TEST_TOKEN")
        if tok:
            r = await c.post("http://127.0.0.1:7353/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                             headers={**hdr, "Authorization": f"Bearer {tok}"})
            assert r.status_code == 200
