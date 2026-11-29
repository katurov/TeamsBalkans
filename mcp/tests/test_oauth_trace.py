"""PB_OAUTH_TRACE: every OAuth request is traced, and no secret reaches the log."""
import base64
import json
import logging
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from pb_mcp.auth import AuthMiddleware, RateLimiter, TokenStore
from pb_mcp.oauth import DEFAULT_REDIRECT_ALLOWLIST, OAuthRouter, OAuthServer
from pb_mcp.oauth_trace import TraceMiddleware, fp, mask_url
from pb_mcp.server import PrefixMiddleware

from test_oauth import BASE, STATIC, GEMINI_UB, ok, pkce, write_tokens

STATE = "state-" + "s" * 40


@pytest.fixture
def traced(tmp_path):
    f = tmp_path / "tokens.json"
    write_tokens(f, ["pb-01", "pb-02"])
    store = TokenStore(str(f))
    srv = OAuthServer(store, base_url=BASE, db_path=str(tmp_path / "o" / "oauth.sqlite"),
                      redirect_allowlist=DEFAULT_REDIRECT_ALLOWLIST, secret=b"k" * 32)
    inner = Starlette(routes=[Route("/mcp", ok, methods=["GET", "POST"])])
    app = PrefixMiddleware(TraceMiddleware(AuthMiddleware(OAuthRouter(inner, srv), store, RateLimiter(1000, 1000), srv),
                                           on=True, secret_check=store.check), "/pb")
    return TestClient(app, base_url=BASE)


def traces(caplog):
    return [json.loads(r.getMessage()[6:]) for r in caplog.records
            if r.name == "pb_mcp.oauth.trace" and r.getMessage().startswith("TRACE ")]


def test_trace_full_flow_masks_secrets(traced, caplog):
    caplog.set_level(logging.INFO, logger="pb_mcp.oauth.trace")
    c = traced
    secrets_seen = [STATIC["pb-01"], STATE]
    c.get("/.well-known/oauth-authorization-server", headers={"User-Agent": "Google-test/1.0"})
    reg = c.post("/register", json={"redirect_uris": [GEMINI_UB], "client_name": "Google",
                                    "token_endpoint_auth_method": "client_secret_post",
                                    "grant_types": ["authorization_code", "refresh_token"]}).json()
    secrets_seen.append(reg["client_secret"])
    v, ch = pkce()
    secrets_seen.append(v)
    page = c.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"], "redirect_uri": GEMINI_UB,
                                       "state": STATE, "code_challenge": ch, "code_challenge_method": "S256",
                                       "scope": "pb.read pb.ask", "resource": BASE + "/mcp"})
    req = re.search(r'name="req" value="([^"]+)"', page.text).group(1).replace("&amp;", "&")
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    cookie = c.cookies.get("pb_csrf")
    secrets_seen += [req, csrf, cookie]
    # a wrong token first: the refusal reason must be traced
    c.post("/authorize", content=urlencode({"req": req, "csrf": csrf, "token": "wrong-token-123", "action": "allow"}),
           headers={"Content-Type": "application/x-www-form-urlencoded"})
    r = c.post("/authorize", content=urlencode([("req", req), ("csrf", csrf), ("token", STATIC["pb-01"]),
                                                ("action", "allow"), ("scope", "pb.read"), ("scope", "pb.ask")]),
               headers={"Content-Type": "application/x-www-form-urlencoded"}, follow_redirects=False)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    secrets_seen.append(code)
    tok = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": GEMINI_UB,
                                 "code_verifier": v, "client_id": reg["client_id"],
                                 "client_secret": reg["client_secret"]}).json()
    secrets_seen += [tok["access_token"], tok["refresh_token"]]
    basic = base64.b64encode(f'{reg["client_id"]}:{reg["client_secret"]}'.encode()).decode()
    secrets_seen.append(basic)
    assert c.post("/mcp", headers={"Authorization": f"Bearer {tok['access_token']}"}, json={"jsonrpc": "2.0"}).status_code == 200
    c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
           headers={"Authorization": f"Basic {basic}"})
    c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": GEMINI_UB,
                           "code_verifier": v, "client_id": reg["client_id"], "client_secret": reg["client_secret"]})
    c.post("/mcp", headers={"Authorization": "Bearer bogus-" + "x" * 30}, json={"jsonrpc": "2.0", "method": "initialize"})
    c.post("/mcp", json={"jsonrpc": "2.0", "method": "initialize"})
    c.post("/revoke", data={"token": tok["refresh_token"], "client_id": reg["client_id"],
                            "client_secret": reg["client_secret"]})

    # the access token pasted as client_id (query) and as client_secret in JSON must be masked too
    c.get("/authorize", params={"response_type": "code", "client_id": STATIC["pb-02"], "redirect_uri": GEMINI_UB,
                                "code_challenge": ch, "code_challenge_method": "S256"})
    c.post("/register", json={"redirect_uris": [GEMINI_UB], "client_name": STATIC["pb-02"]})
    secrets_seen.append(STATIC["pb-02"])
    text = "\n".join(r.getMessage() for r in caplog.records)
    for s in secrets_seen + ["bogus-" + "x" * 30]:
        assert s and s not in text, f"secret leaked into trace: {s[:6]}..."
    t = traces(caplog)
    paths = [(x["method"], x["path"], x["status"]) for x in t]
    assert ("GET", "/.well-known/oauth-authorization-server", 200) in paths
    assert ("POST", "/register", 201) in paths and ("GET", "/authorize", 200) in paths
    assert ("POST", "/authorize", 401) in paths and ("POST", "/authorize", 302) in paths
    assert ("POST", "/token", 200) in paths and ("POST", "/token", 400) in paths and ("POST", "/revoke", 200) in paths
    assert [p for p in paths if p[1] == "/mcp"] == [("POST", "/mcp", 401), ("POST", "/mcp", 401)]   # 200 not traced
    by = {}
    for x in t:
        by.setdefault((x["method"], x["path"], x["status"]), x)
    assert by[("GET", "/.well-known/oauth-authorization-server", 200)]["ua"] == "Google-test/1.0"
    reg_tr = by[("POST", "/register", 201)]
    assert json.loads(reg_tr["resp_body"])["client_secret"] == fp(reg["client_secret"])
    assert by[("GET", "/authorize", 200)]["query"]["state"] == f"<len={len(STATE)}>"
    assert "Неверный или отозванный токен." in by[("POST", "/authorize", 401)]["resp_body"]["p"]
    loc = by[("POST", "/authorize", 302)]["location"]
    assert loc.startswith(GEMINI_UB) and "code=%3Clen%3D" in loc
    assert json.loads(by[("POST", "/token", 400)]["resp_body"])["error"] == "invalid_grant"
    assert [x for x in t if x["path"] == "/token" and x["status"] == 200][1]["req_headers"]["authorization"] == "<present Basic>"
    mcp401 = [x for x in t if x["path"] == "/mcp"]
    assert mcp401[0]["req_headers"]["authorization"] == "<present Bearer>"
    assert json.loads(mcp401[1]["req_body"])["method"] == "initialize"
    assert "www-authenticate" in mcp401[1]["resp_headers"]
    assert "pb_csrf" not in json.dumps(t)


def test_trace_off_by_default(tmp_path, caplog, monkeypatch):
    monkeypatch.delenv("PB_OAUTH_TRACE", raising=False)
    caplog.set_level(logging.INFO, logger="pb_mcp.oauth.trace")
    c = TestClient(TraceMiddleware(Starlette(routes=[Route("/register", ok, methods=["POST"])])), base_url=BASE)
    c.post("/register", json={"client_secret": "x"})
    assert not traces(caplog)


def test_mask_url():
    u = mask_url("https://x.example/cb?code=abcdef&state=123456&iss=https%3A%2F%2Fa")
    assert "abcdef" not in u and "123456" not in u and "iss=https" in u


def test_uvicorn_access_log_hides_query():
    import pb_mcp.server as srvmod
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4:0", "GET", "/authorize?client_id=SECRETTOKEN123456&state=abc&code=zzz", "1.1", 400), None)
    srvmod._AccessLogQueryFilter().filter(rec)
    msg = rec.getMessage()
    assert "SECRETTOKEN" not in msg and "zzz" not in msg and "/authorize?[client_id,state,code]" in msg
