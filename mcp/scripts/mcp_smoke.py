#!/usr/bin/env python3
"""End-to-end check with the official python MCP client over Streamable HTTP.

    PB_TOKEN=... python scripts/mcp_smoke.py https://teamsbalkans.teamof.top/mcp
    python scripts/mcp_smoke.py URL --token-file /path/with/one/token   # file: "<label> <token>" or "<token>"

The token is read from env/file and never printed.

Lists tools/prompts/resources and calls every tool once; exits non-zero on any failure.
"""
import argparse
import asyncio
import json
import os
import sys

import httpx

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

CALLS = [
    ("search", {"query": "Павел Катуров", "type": "entity", "limit": 3}),
    ("get_profile", {"id": "person_pavel_katurov", "detail": "short"}),
    ("find_events", {"organizer": "Startit AI Hub", "limit": 3, "include_talks": False}),
    ("connections", {"a": "person_pavel_katurov", "b": "org_startit"}),
    ("get_talk", {"id": "talk_2025_08_16_katurov", "transcript_blocks": 1}),
    ("ask", {"question": "Когда и где пройдёт GITEX AI Belgrade 2027?"}),
    ("query_sparql", {"query": "SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }"}),
]


def brief(name, sc):
    if name == "search":
        return [r["id"] for r in sc["results"]]
    if name == "get_profile":
        return f'{sc["id"]} / {sc["name"]} / groups={[g["group"] for g in sc["relations"]]}'
    if name == "find_events":
        return [(e["start"][:10] if e["start"] else None, e["id"]) for e in sc["events"]]
    if name == "connections":
        return sc["paths"][0]["text"] if sc["paths"] else "no path"
    if name == "get_talk":
        return f'{sc["name"]} / speakers={[s["id"] for s in sc["speakers"]]}'
    if name == "ask":
        return sc["answer"][:300]
    if name == "query_sparql":
        return sc["rows"]
    return str(sc)[:200]


async def main(url: str, token: str) -> int:
    failures = 0
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={"Accept": "application/json, text/event-stream"})
        print(("OK " if r.status_code == 401 else "ERR") + f" without token -> HTTP {r.status_code}")
        failures += r.status_code != 401
        r = await c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer wrong-token"})
        print(("OK " if r.status_code == 401 else "ERR") + f" wrong token -> HTTP {r.status_code}")
        failures += r.status_code != 401
    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (read, write, _):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"server: {init.serverInfo.name} {init.serverInfo.version}, protocol {init.protocolVersion}")
            tools = await session.list_tools()
            print("tools:", [t.name for t in tools.tools])
            print("prompts:", [p.name for p in (await session.list_prompts()).prompts])
            print("resource templates:", [t.uriTemplate for t in (await session.list_resource_templates()).resourceTemplates])
            for name, args in CALLS:
                r = await session.call_tool(name, args)
                ok = not r.isError and r.structuredContent is not None
                failures += not ok
                info = brief(name, r.structuredContent) if ok else (r.content[0].text if r.content else "?")
                print(f"{'OK ' if ok else 'ERR'} {name}: {json.dumps(info, ensure_ascii=False)[:400]}")
            res = await session.read_resource("pb://entity/org_startit")
            text = res.contents[0].text
            print("OK  resource pb://entity/org_startit:", text.splitlines()[0])
            pr = await session.get_prompt("meeting_dossier", {"person": "Павел Катуров"})
            print("OK  prompt meeting_dossier:", pr.messages[0].content.text[:80].replace("\n", " "))
            bad = await session.call_tool("get_profile", {"id": "x> ?p ?o } ; DROP ALL"})
            print("OK  error handling:" if bad.isError else "ERR error handling:", bad.content[0].text[:160])
            failures += not bad.isError
    print("SMOKE:", "PASS" if failures == 0 else f"{failures} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?", default="https://teamsbalkans.teamof.top/mcp")
    ap.add_argument("--token-file")
    a = ap.parse_args()
    tok = os.environ.get("PB_TOKEN", "")
    if a.token_file:
        tok = open(a.token_file).read().split()[-1]
    if not tok:
        sys.exit("set PB_TOKEN or --token-file")
    raise SystemExit(asyncio.run(main(a.url, tok)))
