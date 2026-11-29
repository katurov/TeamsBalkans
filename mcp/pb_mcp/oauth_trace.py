"""Request/response trace for the OAuth flow (logger ``pb_mcp.oauth.trace``), enabled with PB_OAUTH_TRACE=1.

One JSON line per request to /.well-known/*, /register, /authorize, /token, /revoke and per 401/403 answer on /mcp:
method, path, client IP (X-Real-IP from nginx), User-Agent, request headers, query, body, response status,
headers, body and redirect Location.  Secrets never reach the log:

* ``Authorization`` / ``Cookie`` / ``Set-Cookie`` -> only the fact of presence (and the auth scheme);
* client_secret, code, code_verifier, refresh_token, access_token, token, csrf, req, password, id_token
  -> ``<len=N sha256:abcd>`` (length and the first 4 hex chars of SHA-256, enough to correlate requests);
* state -> ``<len=N>``;
* client_id values that are not our own ``pbc_<hex>`` IDs or https URLs, and any value equal to a valid static
  access token (``secret_check``), -> ``<len=N sha256:abcd>`` (a user once pasted a token into Client ID);
* HTML pages (consent form carries hidden csrf/req fields) -> only title, headings and visible messages.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import logging
import os
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

log = logging.getLogger("pb_mcp.oauth.trace")

SECRET_KEYS = {"client_secret", "code", "code_verifier", "refresh_token", "access_token", "token", "csrf", "req",
               "password", "id_token", "assertion", "client_assertion"}
LENGTH_ONLY_KEYS = {"state"}
HIDDEN_HEADERS = {"authorization", "cookie", "set-cookie", "proxy-authorization"}
MAX_BODY = 4096
MAX_MCP_BODY = 64 * 1024


def enabled() -> bool:
    return os.environ.get("PB_OAUTH_TRACE", "").strip().lower() in ("1", "true", "yes", "on")


def fp(value) -> str:
    s = str(value)
    return f"<len={len(s)} sha256:{hashlib.sha256(s.encode('utf-8', 'replace')).hexdigest()[:4]}>"


_SECRET_CHECK = None
_OWN_CID = re.compile(r"pbc_[0-9a-f]{32}")


def set_secret_check(fn) -> None:
    """fn(value) -> truthy if value is a live static access token."""
    global _SECRET_CHECK
    _SECRET_CHECK = fn


def _is_secret(value) -> bool:
    if _SECRET_CHECK is None or not isinstance(value, str) or not (16 <= len(value) <= 512):
        return False
    try:
        return bool(_SECRET_CHECK(value))
    except Exception:
        return False


def mask_value(key: str, value):
    k = str(key).lower()
    if isinstance(value, str) and _is_secret(value):
        return fp(value)
    if k == "client_id" and isinstance(value, str) and value and not (_OWN_CID.fullmatch(value) or value.startswith("https://")):
        return fp(value)
    if k in SECRET_KEYS:
        return fp(value) if value not in (None, "") else value
    if k in LENGTH_ONLY_KEYS:
        return f"<len={len(str(value))}>" if value is not None else value
    return value


def mask_obj(obj):
    if isinstance(obj, dict):
        return {k: (mask_value(k, v) if not isinstance(v, (dict, list)) else mask_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(x) for x in obj]
    return obj


def mask_pairs(pairs) -> dict:
    out: dict = {}
    for k, v in pairs:
        mv = mask_value(k, v)
        if k in out:
            out[k] = (out[k] if isinstance(out[k], list) else [out[k]]) + [mv]
        else:
            out[k] = mv
    return out


def mask_url(url: str) -> str:
    try:
        u = urlsplit(url)
    except ValueError:
        return "<unparseable>"
    q = urlencode([(k, mask_value(k, v)) for k, v in parse_qsl(u.query, keep_blank_values=True)])
    return urlunsplit((u.scheme, u.netloc, u.path, q, ""))


def mask_headers(raw) -> dict:
    out: dict = {}
    for k, v in raw:
        k = k.decode("latin-1").lower() if isinstance(k, bytes) else str(k).lower()
        v = v.decode("latin-1") if isinstance(v, bytes) else str(v)
        if k in HIDDEN_HEADERS:
            scheme = v.split(" ", 1)[0] if k.endswith("authorization") and " " in v else ""
            v = f"<present{(' ' + scheme) if scheme else ''}>"
        elif k == "location":
            v = mask_url(v)
        out[k] = v if k not in out else f"{out[k]}, {v}"
    return out


_TAG = re.compile(r"<[^>]+>")


def html_summary(text: str) -> dict:
    def grab(tag):
        return [" ".join(_html.unescape(_TAG.sub("", m)).split())[:300]
                for m in re.findall(rf"<{tag}[^>]*>(.*?)</{tag}>", text, re.S | re.I)]
    return {"html_len": len(text), "title": (grab("title") or [""])[0], "h1": grab("h1"), "p": grab("p")[:6]}


def summarize_body(body: bytes, ctype: str, limit: int = MAX_BODY):
    if not body:
        return None
    ctype = (ctype or "").lower()
    text = body.decode("utf-8", "replace")
    if "json" in ctype or text[:1] in "{[":
        try:
            s = json.dumps(mask_obj(json.loads(text)), ensure_ascii=False)
            return s if len(s) <= limit else s[:limit] + f"...<+{len(s) - limit}>"
        except ValueError:
            pass
    if "x-www-form-urlencoded" in ctype:
        return mask_pairs(parse_qsl(text, keep_blank_values=True))
    if "html" in ctype or text.lstrip()[:1] == "<":
        return html_summary(text)
    if "event-stream" in ctype:
        return {"sse_len": len(text)}
    return {"len": len(body), "sha256": hashlib.sha256(body).hexdigest()[:4]}


def is_oauth_path(path: str) -> bool:
    return path.startswith("/.well-known/") or path in ("/register", "/authorize", "/token", "/revoke") \
        or path.endswith("/.well-known/openid-configuration")


class TraceMiddleware:
    """Outer ASGI middleware (after the /pb prefix is stripped).  No-op unless enabled."""

    def __init__(self, app, on: bool | None = None, secret_check=None):
        self.app = app
        self.on = enabled() if on is None else on
        if secret_check is not None:
            set_secret_check(secret_check)

    async def __call__(self, scope, receive, send):
        if not self.on or scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        oauth = is_oauth_path(path)
        mcp = path == "/mcp"
        if not (oauth or mcp):
            return await self.app(scope, receive, send)
        t0 = time.monotonic()
        hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        req_body = b""
        replay = None
        if scope.get("method") in ("POST", "PUT", "PATCH"):
            cap = MAX_MCP_BODY if mcp else 1024 * 1024
            more, msgs = True, []
            while more:
                msg = await receive()
                msgs.append(msg)
                if msg["type"] != "http.request":
                    break
                req_body += msg.get("body", b"")
                more = msg.get("more_body", False)
                if len(req_body) > cap:
                    break
            replay = list(msgs)

        async def recv():
            if replay:
                return replay.pop(0)
            return await receive()

        resp = {"status": None, "headers": [], "body": b""}

        async def snd(message):
            if message["type"] == "http.response.start":
                resp["status"] = message["status"]
                resp["headers"] = message.get("headers", [])
            elif message["type"] == "http.response.body" and len(resp["body"]) < 256 * 1024:
                resp["body"] += message.get("body", b"")
            await send(message)

        err = None
        try:
            await self.app(scope, recv if replay is not None else receive, snd)
        except Exception as e:  # pragma: no cover - logged and re-raised
            err = repr(e)[:300]
            raise
        finally:
            if oauth or (resp["status"] in (401, 403)) or err:
                self._emit(scope, hdrs, req_body, resp, err, t0)

    def _emit(self, scope, hdrs, req_body, resp, err, t0):
        try:
            rh = mask_headers(resp["headers"])
            rec = {
                "method": scope.get("method"), "path": scope.get("path"),
                "ip": hdrs.get("x-real-ip") or (scope.get("client") or ["?"])[0],
                "ua": hdrs.get("user-agent", "")[:300],
                "req_headers": mask_headers(scope.get("headers", [])),
                "query": mask_pairs(parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)),
                "req_body": summarize_body(req_body, hdrs.get("content-type", "")),
                "status": resp["status"], "resp_headers": rh,
                "resp_body": summarize_body(resp["body"], rh.get("content-type", "")),
                "ms": int((time.monotonic() - t0) * 1000),
            }
            if "location" in rh:
                rec["location"] = rh["location"]
            if err:
                rec["exception"] = err
            log.info("TRACE %s", json.dumps(rec, ensure_ascii=False, default=str))
        except Exception as e:  # never break a request because of tracing
            log.warning("trace failed: %r", e)
