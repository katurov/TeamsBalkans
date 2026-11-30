"""query_sparql privacy at query level: user SPARQL runs on a public view without private triples (no network).

All data here is synthetic. Every private value contains the marker SECRET; no query may ever see it."""
import asyncio

import pytest

from pb_mcp.catalog import Catalog, _h
from pb_mcp.config import get_settings
from pb_mcp.ns import DOC, ENT, ONT, SCHEMA
from pb_mcp.service import Service, ToolFailure

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
A, B, MAIL, POL = ENT + "person_alice_example", ENT + "person_bob_example", DOC + "email_0001", ENT + "doc_restricted"
REUSED = "SECRET reused letter paragraph that also appears elsewhere"


def _t(s, p, o):
    return f"<{s}> <{p}> {o} .\n"


NT = "".join([
    _t(A, RDF_TYPE, f"<{SCHEMA}Person>"), _t(A, SCHEMA + "name", '"Alice Example"'),
    _t(A, SCHEMA + "email", '"alice.SECRET@example.org"'), _t(A, SCHEMA + "telephone", '"+381 64 SECRET 000"'),
    _t(A, SCHEMA + "knows", f"<{B}>"),
    _t(B, RDF_TYPE, f"<{SCHEMA}Person>"), _t(B, SCHEMA + "name", '"Bob Example"'),
    _t(B, SCHEMA + "subjectOf", f"<{MAIL}>"), _t(B, SCHEMA + "description", f'"{REUSED}"'),
    _t(MAIL, RDF_TYPE, f"<{SCHEMA}EmailMessage>"), _t(MAIL, SCHEMA + "headline", '"SECRET headline"'),
    _t(MAIL, SCHEMA + "articleBody", f'"{REUSED}"'), _t(MAIL, SCHEMA + "sender", f"<{A}>"),
    f"<{MAIL}> <{SCHEMA}contactPoint> _:b1 .\n", f'_:b1 <{SCHEMA}description> "SECRET in a blank node" .\n',
    f"_:b1 <{SCHEMA}item> _:b2 .\n", f'_:b2 <{SCHEMA}name> "SECRET nested blank node" .\n',
    _t(POL, ONT + "accessPolicy", f"<{ONT}Restricted>"), _t(POL, SCHEMA + "name", '"SECRET restricted doc"'),
    f"<{A}> <{SCHEMA}address> _:b3 .\n", f'_:b3 <{SCHEMA}addressLocality> "Novi Sad" .\n',
])


class FakeFuseki:
    calls = 0

    async def raw(self, query, form, timeout):
        FakeFuseki.calls += 1
        assert "CONSTRUCT" in query  # only the snapshot dump may reach the real graph
        return NT

    async def aclose(self):
        pass


@pytest.fixture(scope="module")
def psvc():
    s = Service(get_settings())
    s.fuseki = FakeFuseki()
    cat = Catalog()
    cat.private |= {MAIL, POL}
    cat.private_literal_hashes.add(_h(REUSED))

    async def get():
        return cat
    s.catalog.get = get
    yield s
    s.public.close()


def run(svc, q, limit=100):
    return asyncio.run(svc.query_sparql(q, limit))


def dump(r) -> str:
    return (r.turtle or "") + repr(r.rows) + repr(r.boolean)


BYPASS = [
    "SELECT ?s ?p ?o WHERE { ?s ?p ?o }",                                                         # variable predicate scan
    'SELECT ?o WHERE { ?s ?p ?o FILTER(regex(str(?o), "@|SECRET", "i")) }',                       # regex FILTER on email
    'SELECT ?s WHERE { ?s ?p ?o FILTER(CONTAINS(STR(?o), "SECRET")) }',
    f"SELECT ?x WHERE {{ <{B}> (!<urn:x:none>)+ ?x }}",                                          # property path
    f"SELECT ?x ?y WHERE {{ <{A}> (<{SCHEMA}knows>/<{SCHEMA}subjectOf>)|^<{SCHEMA}sender> ?x . OPTIONAL {{ ?x ?q ?y }} }}",
    f"DESCRIBE <{MAIL}>", f"DESCRIBE <{A}>", f"DESCRIBE <{POL}>",
    "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
    "SELECT ?g ?s ?p ?o WHERE { GRAPH ?g { ?s ?p ?o } }",
    'SELECT ?o WHERE { { SELECT ?o WHERE { ?s ?p ?o } } FILTER(CONTAINS(STR(?o), "SECRET")) }',  # subquery
    f"SELECT ?p ?o WHERE {{ VALUES ?s {{ <{MAIL}> <{POL}> }} ?s ?p ?o }}",                         # VALUES
    f"SELECT ?o WHERE {{ VALUES ?p {{ <urn:x:none> }} ?s ?p ?o }} ",
    "PREFIX x: <https://schema.org/> SELECT ?b WHERE { ?s x:articleBody ?b }",                    # prefix alias
    'SELECT ?o WHERE { ?s ?p ?o FILTER(?p = IRI(CONCAT("https://schema.org/", "ema", "il"))) }',  # computed IRI
    'SELECT ?s WHERE { ?s a ?t FILTER(STRENDS(STR(?t), "EmailMessage")) }',
    'SELECT ?s WHERE { ?s ?p ?o FILTER(STRSTARTS(STR(?s), "https://teamsbalkans.teamof.top/doc/email_")) }',
    "SELECT ?o WHERE { ?s <https://schema.org/contactPoint>/<https://schema.org/item>* ?b . ?b ?p ?o }",
]


@pytest.mark.parametrize("q", BYPASS)
def test_bypass_attempts_see_no_private_data(psvc, q):
    try:
        r = run(psvc, q)
    except ToolFailure as e:
        assert e.code in ("forbidden", "invalid_query"), e
        return
    text = dump(r)
    assert "SECRET" not in text and "email_0001" not in text and "doc_restricted" not in text, (q, text)
    assert r.filtered_private == 0  # nothing private even reached the post-hoc filter


def test_ask_cannot_probe_private_values(psvc):
    assert run(psvc, 'ASK { ?s ?p ?o FILTER(CONTAINS(STR(?o), "SECRET")) }').boolean is False
    assert run(psvc, f"ASK {{ <{MAIL}> ?p ?o }}").boolean is False
    assert run(psvc, f"ASK {{ ?s ?p <{MAIL}> }}").boolean is False
    assert run(psvc, 'ASK { ?s ?p "Alice Example" }').boolean is True


def test_public_data_still_queryable(psvc):
    r = run(psvc, "SELECT ?n WHERE { ?s a schema:Person ; schema:name ?n } ORDER BY ?n")
    assert [x["n"] for x in r.rows] == ["Alice Example", "Bob Example"]
    r = run(psvc, f"SELECT ?l WHERE {{ <{A}> schema:address/schema:addressLocality ?l }}")
    assert r.rows == [{"l": "Novi Sad"}]
    r = run(psvc, "CONSTRUCT { ?s schema:name ?n } WHERE { ?s a schema:Person ; schema:name ?n }")
    assert "Alice Example" in r.turtle and "schema:name" in r.turtle


def test_explicit_private_predicates_and_service_rejected(psvc):
    for q in ["SELECT ?b WHERE { ?s schema:articleBody ?b }", "SELECT ?e WHERE { ?s <https://schema.org/email> ?e }",
              "SELECT ?s WHERE { ?s a schema:EmailMessage }",
              "SELECT * WHERE { SERVICE <http://example.com/sparql> { ?s ?p ?o } }",
              "SELECT * WHERE { { SELECT ?s WHERE { SERVICE SILENT <http://example.com/s> { ?s ?p ?o } } } }",
              "SELECT * FROM <urn:x> WHERE { ?s ?p ?o }", "INSERT DATA { <urn:a> <urn:b> <urn:c> }"]:
        with pytest.raises(ToolFailure) as e:
            run(psvc, q)
        assert e.value.code in ("forbidden", "invalid_query"), q


def test_runaway_query_times_out_and_worker_recovers(psvc, monkeypatch):
    import dataclasses
    monkeypatch.setattr(psvc, "s", dataclasses.replace(psvc.s, sparql_timeout_s=1))
    heavy = "SELECT (COUNT(*) AS ?n) WHERE { " + " ".join(f"?s{i} ?p{i} ?o{i} ." for i in range(9)) + " }"
    with pytest.raises(ToolFailure) as e:
        run(psvc, heavy)
    assert e.value.code == "timeout"
    assert run(psvc, 'ASK { ?s ?p "Bob Example" }').boolean is True


def test_snapshot_built_once_per_catalog(psvc):
    before = FakeFuseki.calls
    run(psvc, "ASK { ?s ?p ?o }")
    run(psvc, "ASK { ?s ?p ?o }")
    assert FakeFuseki.calls == before
