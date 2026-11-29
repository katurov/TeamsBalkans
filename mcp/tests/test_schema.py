"""Tool schemas: every parameter documented, enums present, outputSchema present (no network)."""
import asyncio

import pb_mcp.server as srv

EXPECTED = {"search", "get_profile", "find_events", "connections", "get_talk", "ask", "query_sparql"}


def tools():
    return asyncio.run(srv.mcp.list_tools())


def test_seven_tools_with_output_schema():
    ts = tools()
    assert {t.name for t in ts} == EXPECTED
    for t in ts:
        assert t.description and len(t.description) > 40, t.name
        assert t.outputSchema and t.outputSchema.get("type") == "object", t.name
        for name, prop in t.inputSchema["properties"].items():
            assert prop.get("description"), f"{t.name}.{name} has no description"


def test_search_type_enum_and_limits():
    t = next(t for t in tools() if t.name == "search")
    p = t.inputSchema["properties"]
    assert set(p["type"]["enum"]) == {"all", "entity", "event", "talk", "block", "quote"}
    assert p["limit"]["maximum"] == 50 and p["limit"]["minimum"] == 1
    assert p["query"]["minLength"] == 1


def test_prompts_and_resource():
    prompts = asyncio.run(srv.mcp.list_prompts())
    assert {p.name for p in prompts} >= {"meeting_dossier", "events_digest", "who_works_on"}
    tmpl = asyncio.run(srv.mcp.list_resource_templates())
    assert any(t.uriTemplate == "pb://entity/{slug}" for t in tmpl)


def test_ids():
    from pb_mcp.ns import ENT, InvalidId, normalize_id
    import pytest
    for v in ["person_pavel_katurov", "pbe:person_pavel_katurov", "entity:person_pavel_katurov",
              ENT + "person_pavel_katurov", "/entity/person_pavel_katurov", "<" + ENT + "person_pavel_katurov>"]:
        assert normalize_id(v) == ("iri", ENT + "person_pavel_katurov"), v
    assert normalize_id("C56DDE67-abe1-51ed-b864-48fabff15f38")[0] == "uuid"
    for bad in ['x> ?p ?o } ; DROP ALL ; SELECT * {<a', "../../etc/passwd", "entity/../x", "foo bar"]:
        with pytest.raises(InvalidId):
            normalize_id(bad)
