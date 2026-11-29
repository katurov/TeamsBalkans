"""Bearer auth + rate limit (no network: wraps a dummy ASGI app with the real middlewares)."""
import hashlib
import json
import os
import time

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from pb_mcp.auth import AuthMiddleware, RateLimiter, TokenStore
from pb_mcp.server import PrefixMiddleware

GOOD, OTHER = "tok-good-" + "x" * 30, "tok-other-" + "y" * 30


async def ok(request):
    return JSONResponse({"ok": True, "label": request.scope.get("state", {}).get("token_label")})


def make(tmp_path, per_min=60, ask_per_min=10):
    f = tmp_path / "tokens.json"
    f.write_text(json.dumps({"tokens": [{"label": "pb-01", "sha256": hashlib.sha256(GOOD.encode()).hexdigest()},
                                        {"label": "pb-02", "sha256": hashlib.sha256(OTHER.encode()).hexdigest()}]}))
    app = Starlette(routes=[Route("/mcp", ok, methods=["GET", "POST"]), Route("/health", ok)])
    store = TokenStore(str(f))
    wrapped = PrefixMiddleware(AuthMiddleware(app, store, RateLimiter(per_min, ask_per_min)), "/pb")
    return TestClient(wrapped), f, store


def call(c, token=None, tool="search", path="/mcp"):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    return c.post(path, headers=h, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}})


def test_health_open(tmp_path):
    c, _, _ = make(tmp_path)
    assert c.get("/health").status_code == 200


def test_no_token_401(tmp_path):
    c, _, _ = make(tmp_path)
    r = call(c)
    assert r.status_code == 401 and r.json()["reason"] == "missing_token"
    assert "Authorization: Bearer" in r.json()["hint"] and r.headers["www-authenticate"].startswith("Bearer")


def test_bad_token_401(tmp_path):
    c, _, _ = make(tmp_path)
    assert call(c, "wrong").status_code == 401
    r = c.post("/mcp", headers={"Authorization": f"Basic {GOOD}"}, json={})
    assert r.status_code == 401


def test_good_token_ok_and_label(tmp_path):
    c, _, _ = make(tmp_path)
    r = call(c, GOOD)
    assert r.status_code == 200 and r.json()["label"] == "pb-01"
    assert call(c, GOOD, path="/pb/mcp").status_code == 200   # with forwarded prefix


def test_revoked_token_401(tmp_path):
    c, f, store = make(tmp_path)
    assert call(c, OTHER).status_code == 200
    data = json.loads(f.read_text())
    data["tokens"] = [t for t in data["tokens"] if t["label"] != "pb-02"]
    f.write_text(json.dumps(data))
    os.utime(f, (time.time() + 5, time.time() + 5))
    store._checked = 0  # skip the 2-second reload throttle
    assert call(c, OTHER).status_code == 401
    assert call(c, GOOD).status_code == 200


def test_missing_file_fails_closed(tmp_path):
    c, f, store = make(tmp_path)
    f.unlink()
    store._checked = 0
    assert call(c, GOOD).status_code == 401


def test_rate_limit_all_and_ask(tmp_path):
    c, _, _ = make(tmp_path, per_min=5, ask_per_min=2)
    assert [call(c, GOOD, "ask").status_code for _ in range(3)] == [200, 200, 429]
    r = call(c, GOOD, "ask")
    assert r.json()["bucket"] == "ask" and int(r.headers["retry-after"]) >= 1
    # ask limit does not block other tools until the general limit is hit
    codes = [call(c, GOOD, "search").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    # limits are per token
    assert call(c, OTHER, "search").status_code == 200


def test_constant_time_lookup_has_no_shortcut(tmp_path):
    _, _, store = make(tmp_path)
    assert store.check(GOOD) == "pb-01" and store.check(OTHER) == "pb-02" and store.check("") is None
