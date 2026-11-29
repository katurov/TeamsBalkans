import pytest

from pb_mcp.sparql_guard import SparqlRejected, guard


def ok(q, limit=100):
    return guard(q, limit, 1000)


def test_select_with_delete_literal_allowed():
    g = ok('SELECT ?s WHERE {?s schema:name ?n FILTER(CONTAINS(LCASE(?n),"delete"))}')
    assert g.form == "SELECT" and "LIMIT 100" in g.text and "PREFIX schema:" in g.text


def test_variable_named_insert_allowed():
    assert ok("SELECT ?insert WHERE {?insert ?p ?o}").form == "SELECT"


@pytest.mark.parametrize("q", [
    "INSERT DATA { <a:b> <a:c> <a:d> }",
    "DELETE WHERE { ?s ?p ?o }",
    "LOAD <http://example.com/x.ttl>",
    "SELECT * WHERE {?s ?p ?o}; INSERT DATA { <a:b> <a:c> <a:d> }",
    "SELECT * WHERE { SERVICE <http://example.com/sparql> { ?s ?p ?o } }",
    "SELECT * FROM <http://example.com/g> WHERE { ?s ?p ?o }",
    "DROP ALL",
    "CLEAR DEFAULT",
])
def test_forbidden(q):
    with pytest.raises(SparqlRejected) as e:
        ok(q)
    assert e.value.code in ("forbidden", "invalid_query")


def test_limit_enforced():
    g = guard("SELECT * WHERE {?s ?p ?o} LIMIT 50000", 100, 1000)
    assert g.applied_limit == 100 and "LIMIT 100" in g.text and "50000" not in g.text
    g = guard("SELECT * WHERE {?s ?p ?o} LIMIT 5", 100, 1000)
    assert g.applied_limit == 5


def test_ask_construct():
    assert ok("ASK {?s ?p ?o}").form == "ASK"
    assert ok("CONSTRUCT {?s ?p ?o} WHERE {?s ?p ?o} LIMIT 2").form == "CONSTRUCT"
    assert ok("DESCRIBE pbe:person_pavel_katurov").form == "DESCRIBE"


def test_syntax_error():
    with pytest.raises(SparqlRejected) as e:
        ok("SELECT WHERE {")
    assert e.value.code == "invalid_query"
