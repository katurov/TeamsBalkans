#!/usr/bin/env python3
"""End-to-end OAuth test with the real MCP python client (OAuthClientProvider).

  PB_TOKEN=<static token> python scripts/oauth_e2e.py --url https://teamsbalkans.teamof.top/mcp \\
        [--connect 127.0.0.1:7353]

--connect sends every request for the public host to a local plain-HTTP address while keeping the
Host header (so it works before nginx/DNS/TLS for the domain are live).  No token is ever printed.
"""
import argparse
import asyncio
import os
import re
import sys
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

CALLBACK = "http://localhost:33418/callback"


class Rewrite(httpx.AsyncBaseTransport):
    def __init__(self, host, target):
        self.host, self.target = host, target
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        if not (self.target and request.url.host == self.host):
            return await self.inner.handle_async_request(request)
        h, _, p = self.target.partition(":")
        headers = httpx.Headers(request.headers)
        headers["host"] = self.host
        headers["x-forwarded-proto"] = "https"
        fwd = httpx.Request(request.method, request.url.copy_with(scheme="http", host=h, port=int(p or 80)),
                            headers=headers, stream=request.stream, extensions=request.extensions)
        resp = await self.inner.handle_async_request(fwd)
        return resp  # httpx binds the response to the *original* request (cookies stay on the public host)

    async def aclose(self):
        await self.inner.aclose()


class Mem(TokenStorage):
    def __init__(self):
        self.tokens, self.client = None, None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, t: OAuthToken):
        self.tokens = t

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, c: OAuthClientInformationFull):
        self.client = c


ok_all = True


def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print(f"{'PASS' if cond else 'FAIL'}  {name}{('  ' + detail) if detail and not cond else ''}")


async def run(url, connect, token, scopes):
    host = urlsplit(url).hostname
    transport = lambda: Rewrite(host, connect)  # noqa: E731
    queue: asyncio.Queue = asyncio.Queue()
    browser = httpx.AsyncClient(transport=transport(), follow_redirects=False, timeout=30)

    async def redirect_handler(auth_url: str):
        q = parse_qs(urlsplit(auth_url).query)
        check("authorize url has S256 PKCE", q.get("code_challenge_method") == ["S256"])
        check("authorize url has resource", q.get("resource", [""])[0].startswith(url.rsplit("/mcp", 1)[0]))
        page = await browser.get(auth_url)
        check("consent page 200", page.status_code == 200, str(page.status_code))
        check("consent page shows redirect host", "localhost:33418" in page.text)
        req = re.search(r'name="req" value="([^"]+)"', page.text).group(1).replace("&amp;", "&")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        body = [("req", req), ("csrf", csrf), ("token", token), ("action", "allow")] + [("scope", s) for s in scopes]
        r = await browser.post(url.rsplit("/mcp", 1)[0] + "/authorize", content=urlencode(body),
                               headers={"content-type": "application/x-www-form-urlencoded"})
        check("consent POST -> 302", r.status_code == 302, str(r.status_code))
        loc = parse_qs(urlsplit(r.headers.get("location", "")).query)
        check("redirect carries iss", loc.get("iss") == [url.rsplit("/mcp", 1)[0]])
        await queue.put((loc["code"][0], loc.get("state", [None])[0]))

    async def callback_handler():
        return await queue.get()

    storage = Mem()
    provider = OAuthClientProvider(
        server_url=url,
        client_metadata=OAuthClientMetadata(client_name="PB e2e (python mcp client)", redirect_uris=[CALLBACK],
                                            grant_types=["authorization_code", "refresh_token"],
                                            response_types=["code"], token_endpoint_auth_method="none",
                                            scope=" ".join(scopes)),
        storage=storage, redirect_handler=redirect_handler, callback_handler=callback_handler, timeout=60)
    async with httpx.AsyncClient(transport=transport(), auth=provider, timeout=120, follow_redirects=True) as http:
        async with streamable_http_client(url, http_client=http) as (r, w, _):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                check("initialize via OAuth", init.serverInfo.name == "PeopleBalkans", init.serverInfo.version)
                tools = await s.list_tools()
                check("tools/list (7 tools)", len(tools.tools) == 7)
                res = await s.call_tool("search", {"query": "Belgrade AI meetup", "limit": 3})
                check("search works", not res.isError)
                if "pb.ask" in scopes:
                    res = await s.call_tool("ask", {"question": "Кто организует AI митапы в Белграде?"})
                    check("ask works with pb.ask", not res.isError)
    t, cl = storage.tokens, storage.client
    check("got access+refresh token", bool(t and t.access_token and t.refresh_token))
    base = url.rsplit("/mcp", 1)[0]
    async with httpx.AsyncClient(transport=transport(), timeout=30) as c:
        if "pb.ask" not in scopes:
            ra = await c.post(base + "/mcp", headers={"authorization": f"Bearer {t.access_token}",
                                                      "accept": "application/json, text/event-stream"},
                              json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "ask", "arguments": {"question": "test"}}})
            check("ask refused without pb.ask (403 insufficient_scope)",
                  ra.status_code == 403 and "insufficient_scope" in ra.headers.get("www-authenticate", ""))
        r1 = await c.post(base + "/token", data={"grant_type": "refresh_token", "refresh_token": t.refresh_token,
                                                  "client_id": cl.client_id})
        check("refresh -> 200 and rotated", r1.status_code == 200 and r1.json()["refresh_token"] != t.refresh_token)
        r2 = await c.post(base + "/token", data={"grant_type": "refresh_token", "refresh_token": t.refresh_token,
                                                  "client_id": cl.client_id})
        check("old refresh token rejected", r2.status_code == 400 and r2.json().get("error") == "invalid_grant")
        new = r1.json()
        r3 = await c.post(base + "/mcp", headers={"authorization": f"Bearer {new['access_token']}",
                                                  "accept": "application/json, text/event-stream"},
                          json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        check("reuse detection revoked the grant (new access token dead)", r3.status_code == 401, str(r3.status_code))
        r4 = await c.post(base + "/revoke", data={"token": new["refresh_token"], "client_id": cl.client_id})
        check("revoke -> 200", r4.status_code == 200)
        r5 = await c.post(base + "/mcp", json={})
        check("401 has resource_metadata", "resource_metadata=" in r5.headers.get("www-authenticate", ""))
    await browser.aclose()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://teamsbalkans.teamof.top/mcp")
    ap.add_argument("--connect", default="")
    a = ap.parse_args()
    token = os.environ.get("PB_TOKEN", "")
    if not token:
        sys.exit("set PB_TOKEN (static token, never printed)")
    print("== run 1: scopes pb.read pb.ask")
    asyncio.run(run(a.url, a.connect, token, ["pb.read", "pb.ask"]))
    print("== run 2: scope pb.read only")
    asyncio.run(run(a.url, a.connect, token, ["pb.read"]))
    print("RESULT", "PASS" if ok_all else "FAIL")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
