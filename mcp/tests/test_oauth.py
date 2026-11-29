"""Full OAuth 2.1 flow against the real AuthMiddleware + OAuthRouter (dummy MCP app, no network)."""
import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from pb_mcp.auth import AuthMiddleware, RateLimiter, TokenStore
from pb_mcp.oauth import FailureGuard, OAuthRouter, OAuthServer, RedirectPolicy, DEFAULT_REDIRECT_ALLOWLIST
from pb_mcp.server import PrefixMiddleware

BASE = "https://teamsbalkans.teamof.top"
HOST = "teamsbalkans.teamof.top"
STATIC = {"pb-01": "static-one-" + "a" * 30, "pb-02": "static-two-" + "b" * 30}
CB = "http://localhost:33418/callback"
GEMINI_CB = "https://oauth-redirect.googleusercontent.com/r/my-project"


async def ok(request):
    return JSONResponse({"ok": True, "label": request.scope.get("state", {}).get("token_label"),
                         "via": request.scope.get("state", {}).get("auth_via")})


def write_tokens(f, labels):
    f.write_text(json.dumps({"tokens": [{"label": l, "sha256": hashlib.sha256(STATIC[l].encode()).hexdigest()}
                                        for l in labels]}))


@pytest.fixture
def env(tmp_path):
    f = tmp_path / "tokens.json"
    write_tokens(f, ["pb-01", "pb-02"])
    store = TokenStore(str(f))
    srv = OAuthServer(store, base_url=BASE, db_path=str(tmp_path / "o" / "oauth.sqlite"),
                      redirect_allowlist=DEFAULT_REDIRECT_ALLOWLIST, secret=b"k" * 32,
                      failure_guard=FailureGuard(per_ip=3, global_=10))
    inner = Starlette(routes=[Route("/mcp", ok, methods=["GET", "POST"]), Route("/health", ok)])
    app = PrefixMiddleware(AuthMiddleware(OAuthRouter(inner, srv), store, RateLimiter(1000, 1000), srv), "/pb")
    c = TestClient(app, base_url=BASE)
    return c, srv, store, f


def pkce():
    v = secrets.token_urlsafe(48)
    return v, base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def register(c, uris=(CB,), method="none", name="Test Client"):
    return c.post("/register", json={"redirect_uris": list(uris), "client_name": name,
                                     "token_endpoint_auth_method": method,
                                     "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})


def consent(c, cid, challenge, scope="pb.read pb.ask", ru=CB, state="st-1", resource=BASE + "/mcp"):
    r = c.get("/authorize", params={"response_type": "code", "client_id": cid, "redirect_uri": ru, "state": state,
                                    "code_challenge": challenge, "code_challenge_method": "S256",
                                    "scope": scope, "resource": resource}, follow_redirects=False)
    return r


def form_fields(html):
    return {"req": re.search(r'name="req" value="([^"]+)"', html).group(1).replace("&amp;", "&"),
            "csrf": re.search(r'name="csrf" value="([^"]+)"', html).group(1)}


def approve(c, page, token, scopes=("pb.read", "pb.ask"), action="allow"):
    data = form_fields(page.text)
    data.update(token=token, action=action)
    body = [(k, v) for k, v in data.items()] + [("scope", s) for s in scopes]
    from urllib.parse import urlencode
    return c.post("/authorize", content=urlencode(body), follow_redirects=False,
                  headers={"Content-Type": "application/x-www-form-urlencoded"})


def full_flow(c, label="pb-01", scopes=("pb.read", "pb.ask"), ru=CB, method="none"):
    reg = register(c, uris=(ru,), method=method).json()
    v, ch = pkce()
    page = consent(c, reg["client_id"], ch, ru=ru)
    assert page.status_code == 200
    r = approve(c, page, STATIC[label], scopes)
    assert r.status_code == 302, r.text
    q = parse_qs(urlsplit(r.headers["location"]).query)
    data = {"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": ru, "code_verifier": v,
            "client_id": reg["client_id"], "resource": BASE + "/mcp"}
    if reg.get("client_secret"):
        data["client_secret"] = reg["client_secret"]
    t = c.post("/token", data=data)
    assert t.status_code == 200, t.text
    return reg, t.json()


def mcp(c, token, tool="search"):
    return c.post("/mcp", headers={"Authorization": f"Bearer {token}"},
                  json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}})


# ------------------------------------------------------------------ metadata
def test_metadata(env):
    c, *_ = env
    for p in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        m = c.get(p).json()
        assert m["issuer"] == BASE and m["authorization_endpoint"] == BASE + "/authorize"
        assert m["token_endpoint"] == BASE + "/token" and m["registration_endpoint"] == BASE + "/register"
        assert m["revocation_endpoint"] == BASE + "/revoke"
        assert m["code_challenge_methods_supported"] == ["S256"] and "code" in m["response_types_supported"]
        assert set(m["grant_types_supported"]) == {"authorization_code", "refresh_token"}
        assert {"pb.read", "pb.ask"} <= set(m["scopes_supported"])
        assert m["authorization_response_iss_parameter_supported"] is True
    for p in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        prm = c.get(p).json()
        assert prm["resource"] == BASE + "/mcp" and prm["authorization_servers"] == [BASE]


def test_401_has_resource_metadata(env):
    c, *_ = env
    r = c.post("/mcp", json={})
    assert r.status_code == 401
    w = r.headers["www-authenticate"]
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in w
    # old /pb path on the IP keeps the plain Bearer challenge
    r = c.post("/pb/mcp", json={}, headers={"Host": "203.0.113.10", "X-Forwarded-Prefix": "/pb"})
    assert r.status_code == 401 and "resource_metadata" not in r.headers["www-authenticate"]


def test_static_bearer_still_works(env):
    c, *_ = env
    r = mcp(c, STATIC["pb-01"])
    assert r.status_code == 200 and r.json()["label"] == "pb-01" and r.json()["via"] == "static"
    r = c.post("/pb/mcp", headers={"Authorization": f"Bearer {STATIC['pb-02']}", "Host": "203.0.113.10"}, json={})
    assert r.status_code == 200 and r.json()["label"] == "pb-02"


# ------------------------------------------------------------------ DCR / redirect policy
def test_dcr_and_bad_redirect(env):
    c, *_ = env
    r = register(c)
    assert r.status_code == 201 and r.json()["client_id"].startswith("pbc_") and "client_secret" not in r.json()
    r = register(c, method="client_secret_basic")
    assert r.status_code == 201 and r.json()["client_secret"]
    for bad in ("https://evil.example/callback", "http://localhost:1@evil.com/callback",
                "https://claude.ai.evil.com/api/mcp/auth_callback", "https://claude.ai/api/mcp/auth_callback#x",
                "http://claude.ai/api/mcp/auth_callback", "https://oauth-redirect.googleusercontent.com/x/y"):
        r = register(c, uris=(bad,))
        assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri", bad


def test_redirect_policy_known_clients():
    p = RedirectPolicy(DEFAULT_REDIRECT_ALLOWLIST)
    for good in ("https://claude.ai/api/mcp/auth_callback", "https://chatgpt.com/connector_platform_oauth_redirect",
                 "https://chatgpt.com/connector/oauth/abc123", GEMINI_CB,
                 "https://oauth-redirect-sandbox.googleusercontent.com/a/x", CB, "http://127.0.0.1:5555/callback"):
        assert p.allowed(good), good
    for bad in ("https://chatgpt.com/connector/oauth/", "http://localhost/callback", "https://localhost:3/callback",
                "http://localhost:3/other", "https://oauth-redirect.googleusercontent.com/r/"):
        assert not p.allowed(bad), bad


def test_authorize_bad_redirect_not_followed(env):
    c, *_ = env
    reg = register(c).json()
    _, ch = pkce()
    r = consent(c, reg["client_id"], ch, ru="http://localhost:9999/callback")  # allowed pattern, not registered
    assert r.status_code == 400 and "location" not in r.headers
    r = consent(c, "pbc_nope", ch)
    assert r.status_code == 400


def test_pkce_required(env):
    c, *_ = env
    reg = register(c).json()
    r = c.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"], "redirect_uri": CB,
                                    "state": "s", "code_challenge": "x" * 43, "code_challenge_method": "plain"},
              follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["error"] == ["invalid_request"] and q["iss"] == [BASE] and q["state"] == ["s"]


# ------------------------------------------------------------------ authorize + token
def test_full_flow_code_refresh_rotation_reuse(env):
    c, srv, *_ = env
    reg, tok = full_flow(c)
    assert tok["token_type"] == "Bearer" and tok["expires_in"] == 3600 and tok["scope"] == "pb.read pb.ask"
    r = mcp(c, tok["access_token"])
    assert r.status_code == 200 and r.json()["label"] == "pb-01" and r.json()["via"] == "oauth"
    assert mcp(c, tok["access_token"], "ask").status_code == 200
    # refresh with rotation
    r1 = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                "client_id": reg["client_id"]})
    assert r1.status_code == 200
    new = r1.json()
    assert new["refresh_token"] != tok["refresh_token"] and new["access_token"] != tok["access_token"]
    # re-use of the old refresh token -> rejected and the whole grant dies
    r2 = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                "client_id": reg["client_id"]})
    assert r2.status_code == 400 and r2.json()["error"] == "invalid_grant"
    assert mcp(c, new["access_token"]).status_code == 401
    r3 = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": new["refresh_token"],
                                "client_id": reg["client_id"]})
    assert r3.status_code == 400


def test_iss_and_state_in_redirect(env):
    c, *_ = env
    reg = register(c).json()
    v, ch = pkce()
    r = approve(c, consent(c, reg["client_id"], ch, state="xyz"), STATIC["pb-02"])
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["iss"] == [BASE] and q["state"] == ["xyz"] and q["code"]
    # deny -> access_denied with iss
    r = approve(c, consent(c, reg["client_id"], ch), "", action="deny")
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["error"] == ["access_denied"] and q["iss"] == [BASE]


def test_code_single_use_and_pkce_checked(env):
    c, *_ = env
    reg = register(c).json()
    v, ch = pkce()
    r = approve(c, consent(c, reg["client_id"], ch), STATIC["pb-01"])
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    bad = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CB,
                                 "code_verifier": pkce()[0], "client_id": reg["client_id"]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    again = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CB,
                                   "code_verifier": v, "client_id": reg["client_id"]})
    assert again.status_code == 400  # code burnt


def test_confidential_client_needs_secret(env):
    c, *_ = env
    reg, tok = full_flow(c, method="client_secret_post")
    r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                               "client_id": reg["client_id"], "client_secret": "wrong"})
    assert r.status_code == 401 and r.json()["error"] == "invalid_client"
    basic = base64.b64encode(f"{reg['client_id']}:{reg['client_secret']}".encode()).decode()
    r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
               headers={"Authorization": f"Basic {basic}"})
    assert r.status_code == 200


def test_bad_static_token_and_bruteforce(env):
    c, *_ = env
    reg = register(c).json()
    _, ch = pkce()
    page = consent(c, reg["client_id"], ch)
    for _ in range(3):
        r = approve(c, page, "nope")
        assert r.status_code == 401 and "Неверный" in r.text
    r = approve(c, page, STATIC["pb-01"])  # even the right token is refused while locked
    assert r.status_code == 429


def test_csrf_required(env):
    c, *_ = env
    reg = register(c).json()
    _, ch = pkce()
    page = consent(c, reg["client_id"], ch)
    data = form_fields(page.text)
    c.cookies.clear()
    r = c.post("/authorize", data={**data, "token": STATIC["pb-01"], "action": "allow"}, follow_redirects=False)
    assert r.status_code == 403
    page = consent(c, reg["client_id"], ch)
    data = form_fields(page.text)
    r = c.post("/authorize", data={**data, "csrf": "forged", "token": STATIC["pb-01"], "action": "allow"},
               follow_redirects=False)
    assert r.status_code == 403
    r = c.post("/authorize", data={**form_fields(consent(c, reg["client_id"], ch).text), "token": STATIC["pb-01"],
                                   "action": "allow"}, headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403


def test_consent_page_shows_client_and_host(env):
    c, *_ = env
    reg = register(c, uris=("https://claude.ai/api/mcp/auth_callback",), name="Claude <b>x</b>").json()
    _, ch = pkce()
    page = consent(c, reg["client_id"], ch, ru="https://claude.ai/api/mcp/auth_callback")
    assert page.status_code == 200 and "claude.ai" in page.text and "&lt;b&gt;" in page.text
    assert "pb.ask" in page.text and "Разрешить" in page.text and page.headers["x-frame-options"] == "DENY"
    reg2 = register(c).json()
    assert "localhost" in consent(c, reg2["client_id"], ch).text and "Внимание" in consent(c, reg2["client_id"], ch).text


def test_ask_requires_scope(env):
    c, *_ = env
    _, tok = full_flow(c, scopes=("pb.read",))
    assert tok["scope"] == "pb.read"
    assert mcp(c, tok["access_token"]).status_code == 200
    r = mcp(c, tok["access_token"], "ask")
    assert r.status_code == 403 and r.json()["error"] == "insufficient_scope"
    assert 'error="insufficient_scope"' in r.headers["www-authenticate"]


def test_revoke_endpoint(env):
    c, *_ = env
    reg, tok = full_flow(c)
    r = c.post("/revoke", data={"token": tok["access_token"], "client_id": reg["client_id"]})
    assert r.status_code == 200
    assert mcp(c, tok["access_token"]).status_code == 401
    r = c.post("/revoke", data={"token": tok["refresh_token"], "client_id": reg["client_id"]})
    assert r.status_code == 200
    r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                               "client_id": reg["client_id"]})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert c.post("/revoke", data={"token": "unknown", "client_id": reg["client_id"]}).status_code == 200


def test_revoking_static_token_kills_grants(env, monkeypatch):
    c, srv, store, f = env
    reg, tok = full_flow(c, label="pb-02")
    assert mcp(c, tok["access_token"]).status_code == 200
    write_tokens(f, ["pb-01"])  # manage_tokens.py revoke pb-02
    import os, time
    os.utime(f, (time.time() + 5, time.time() + 5))
    store._checked = 0
    assert mcp(c, tok["access_token"]).status_code == 401
    r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                               "client_id": reg["client_id"]})
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    assert srv.db.revoke_label("pb-02") == 1


def test_gemini_persistent_refresh(env):
    c, *_ = env
    reg, tok = full_flow(c, ru=GEMINI_CB, method="client_secret_post")
    for _ in range(2):
        r = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                   "client_id": reg["client_id"], "client_secret": reg["client_secret"]})
        assert r.status_code == 200 and r.json()["refresh_token"] == tok["refresh_token"]
        assert mcp(c, r.json()["access_token"]).status_code == 200


def test_bad_resource_rejected(env):
    c, *_ = env
    reg = register(c).json()
    _, ch = pkce()
    r = consent(c, reg["client_id"], ch, resource="https://other.example/mcp")
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["error"] == ["invalid_target"]


def test_cleanup_unused_dcr(env):
    c, srv, *_ = env
    cid = register(c).json()["client_id"]
    srv.db.q("UPDATE clients SET created=0 WHERE client_id=?", (cid,))
    assert srv.db.cleanup(7)["dcr_clients"] == 1


def test_no_secrets_in_db(env):
    c, srv, *_ = env
    reg, tok = full_flow(c, method="client_secret_post")
    dump = "\n".join(srv.db.db.iterdump())
    for s in (tok["access_token"], tok["refresh_token"], reg["client_secret"], STATIC["pb-01"]):
        assert s not in dump


def test_manage_tokens_revoke_hits_oauth_db(tmp_path, monkeypatch):
    import importlib.util, sys
    base = tmp_path / "base"
    (base / "auth").mkdir(parents=True)
    write_tokens(base / "auth" / "tokens.json", ["pb-01", "pb-02"])
    store = TokenStore(str(base / "auth" / "tokens.json"))
    srv = OAuthServer(store, base_url=BASE, db_path=str(base / "oauth" / "oauth.sqlite"),
                      redirect_allowlist=DEFAULT_REDIRECT_ALLOWLIST, secret=b"k" * 32)
    inner = Starlette(routes=[Route("/mcp", ok, methods=["POST"])])
    c = TestClient(PrefixMiddleware(AuthMiddleware(OAuthRouter(inner, srv), store, RateLimiter(1000, 1000), srv), "/pb"),
                   base_url=BASE)
    full_flow(c, label="pb-02")
    monkeypatch.setenv("PB_BASE", str(base))
    spec = importlib.util.spec_from_file_location("mt", "scripts/manage_tokens.py")
    mt = importlib.util.module_from_spec(spec); spec.loader.exec_module(mt)
    monkeypatch.setattr(sys, "argv", ["manage_tokens.py", "revoke", "pb-02"])
    mt.main()
    assert srv.db.one("SELECT COUNT(*) n FROM grants WHERE label='pb-02' AND revoked IS NULL")["n"] == 0
    assert srv.db.one("SELECT COUNT(*) n FROM tokens WHERE label='pb-02' AND revoked IS NULL")["n"] == 0


def test_manual_client_with_pattern(env):
    c, srv, *_ = env
    cid, secret = srv.create_manual_client("Gemini", ["https://oauth-redirect.googleusercontent.com/r/*"])
    v, ch = pkce()
    page = consent(c, cid, ch, ru=GEMINI_CB)
    assert page.status_code == 200 and "вручную" in page.text
    r = approve(c, page, STATIC["pb-01"])
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    t = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": GEMINI_CB,
                               "code_verifier": v, "client_id": cid, "client_secret": secret})
    assert t.status_code == 200
    assert consent(c, cid, ch, ru="https://claude.ai/api/mcp/auth_callback").status_code == 400


def test_bruteforce_counts_real_ip_not_proxy(env):
    c, srv, *_ = env
    reg = register(c).json()
    _, ch = pkce()
    page = consent(c, reg["client_id"], ch)
    data = form_fields(page.text)

    def post(ip, xff=None):
        h = {"Content-Type": "application/x-www-form-urlencoded", "X-Real-IP": ip}
        if xff:
            h["X-Forwarded-For"] = xff
        from urllib.parse import urlencode
        return c.post("/authorize", content=urlencode({**data, "token": "nope", "action": "allow"}),
                      headers=h, follow_redirects=False)
    for _ in range(3):
        assert post("203.0.113.5", xff="1.2.3.4").status_code == 401
    assert post("203.0.113.5", xff="9.9.9.9").status_code == 429   # spoofed XFF does not help
    assert post("198.51.100.7").status_code == 401                 # another client is not locked


def test_landing_page_public(env):
    from pb_mcp.landing import landing_html
    h = landing_html(BASE, "2.1.0")
    assert f"{BASE}/mcp" in h and "Connected Apps" in h and "Add custom connector" in h and "Add custom MCP server" in h
    for s in STATIC.values():
        assert s not in h


GEMINI_UB = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-5fc3c582fb9067ef38593b78"
GOOGLE_CID = "gEmInI-platform-issued-client-id-000000000aZ"


def test_gemini_platform_issued_client(env):
    """Gemini starts /authorize with a Google-issued client_id and no /register (seen in production)."""
    c, srv, *_ = env
    v, ch = pkce()
    page = consent(c, GOOGLE_CID, ch, ru=GEMINI_UB)
    assert page.status_code == 200 and "Google" in page.text
    assert srv.db.one("SELECT COUNT(*) n FROM clients")["n"] == 0          # nothing stored before consent
    assert approve(c, page, "wrong-token").status_code == 401
    assert srv.db.one("SELECT COUNT(*) n FROM clients")["n"] == 0
    r = approve(c, page, STATIC["pb-01"])
    assert r.status_code == 302 and r.headers["location"].startswith(GEMINI_UB + "?")
    row = srv.db.one("SELECT * FROM clients WHERE client_id=?", (GOOGLE_CID,))
    assert row["source"] == "auto" and row["secret_hash"] is None and json.loads(row["redirect_uris"]) == [GEMINI_UB]
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    # Gemini may authenticate with basic auth and some secret; the client is public, PKCE protects the code
    basic = base64.b64encode(f"{GOOGLE_CID}:whatever".encode()).decode()
    t = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": GEMINI_UB,
                               "code_verifier": v}, headers={"Authorization": f"Basic {basic}"})
    assert t.status_code == 200, t.text
    tok = t.json()
    assert mcp(c, tok["access_token"]).status_code == 200
    r2 = c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": GOOGLE_CID})
    assert r2.status_code == 200 and r2.json()["refresh_token"] == tok["refresh_token"]   # persistent linking
    # second connection by the same Google client works; the stored client stays bound to its redirect URI
    _, ch2 = pkce()
    assert consent(c, GOOGLE_CID, ch2, ru=GEMINI_UB).status_code == 200
    other = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-000000000000000000000000"
    assert consent(c, GOOGLE_CID, ch2, ru=other).status_code == 400


@pytest.mark.parametrize("cid,ru", [
    (GOOGLE_CID, "https://evil.example/r/user_bound_custom-mcp-5fc3c582fb9067ef38593b78"),
    (GOOGLE_CID, "https://oauth-redirect.googleusercontent.com/r/my-project"),           # not user-bound
    (GOOGLE_CID, "https://oauth-redirect.googleusercontent.com/a/user_bound_custom-mcp-1"),
    (GOOGLE_CID, "http://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1"),
    (GOOGLE_CID, "https://oauth-redirect.googleusercontent.com:8443/r/user_bound_custom-mcp-1"),
    (GOOGLE_CID, GEMINI_UB + "?x=1"),
    (GOOGLE_CID, "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1/../x"),
    (GOOGLE_CID, "https://claude.ai/api/mcp/auth_callback"),
    ("short", GEMINI_UB),
    ("pbc_" + "0" * 32, GEMINI_UB),                                                     # our own namespace
    ("bad id with spaces!!!!!", GEMINI_UB),
])
def test_unknown_client_still_rejected(env, cid, ru):
    c, srv, *_ = env
    _, ch = pkce()
    r = consent(c, cid, ch, ru=ru)
    assert r.status_code == 400 and "location" not in r.headers
    assert srv.db.one("SELECT COUNT(*) n FROM clients")["n"] == 0


def test_auto_clients_can_be_disabled(tmp_path):
    f = tmp_path / "tokens.json"
    write_tokens(f, ["pb-01"])
    store = TokenStore(str(f))
    srv = OAuthServer(store, base_url=BASE, db_path=str(tmp_path / "o.sqlite"), redirect_allowlist=DEFAULT_REDIRECT_ALLOWLIST,
                      secret=b"k" * 32, auto_client_hosts="")
    c = TestClient(AuthMiddleware(OAuthRouter(Starlette(routes=[]), srv), store, RateLimiter(1000, 1000), srv), base_url=BASE)
    _, ch = pkce()
    assert consent(c, GOOGLE_CID, ch, ru=GEMINI_UB).status_code == 400


def test_static_token_pasted_as_client_id(env, caplog):
    """Seen in production: the user pasted the access token into Gemini's Client ID field."""
    import logging
    caplog.set_level(logging.INFO)
    c, srv, *_ = env
    _, ch = pkce()
    r = consent(c, STATIC["pb-01"], ch, ru=GEMINI_UB)
    assert r.status_code == 400 and "токен доступа" in r.text and STATIC["pb-01"] not in r.text
    assert srv.db.one("SELECT COUNT(*) n FROM clients")["n"] == 0
    t = c.post("/token", data={"grant_type": "authorization_code", "code": "x", "code_verifier": "y",
                               "client_id": STATIC["pb-01"], "client_secret": STATIC["pb-02"]})
    assert t.status_code == 401 and t.json()["error"] == "invalid_client"
    consent(c, "some-unknown-client-id-1234567890", ch, ru="https://evil.example/cb")
    text = "\n".join(rec.getMessage() for rec in caplog.records if not rec.name.startswith("httpx"))
    assert STATIC["pb-01"] not in text and STATIC["pb-02"] not in text and "some-unknown-client" not in text
