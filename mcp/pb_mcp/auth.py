"""Bearer-token auth + per-token rate limit for the MCP HTTP app.

Only SHA-256 hashes of tokens are stored (tokens.json, mounted read-only into the container).
Tokens themselves are never logged; logs carry the token label (pb-01 ...).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from collections import defaultdict, deque

log = logging.getLogger("pb_mcp.auth")

OPEN_PATHS = {"/health", "/"}
HINT = ("Send the header Authorization: Bearer <token> or connect with OAuth. Tokens are issued by the server owner; "
        "client config example: {\"headers\": {\"Authorization\": \"Bearer <token>\"}}")


def sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TokenStore:
    """Loads {"tokens": [{"label": "pb-01", "sha256": "..."}]}; reloads when the file changes."""

    def __init__(self, path: str):
        self.path = path
        self._mtime: float | None = None
        self._entries: list[tuple[str, bytes]] = []
        self._checked = 0.0

    def _maybe_reload(self):
        now = time.time()
        if now - self._checked < 2:
            return
        self._checked = now
        try:
            mt = os.stat(self.path).st_mtime
        except OSError:
            if self._entries or self._mtime is None:
                log.warning("token file %s not found: all MCP requests will be rejected", self.path)
            self._entries, self._mtime = [], -1
            return
        if mt == self._mtime:
            return
        try:
            data = json.load(open(self.path, encoding="utf-8"))
            entries = [(str(t["label"]), bytes.fromhex(t["sha256"])) for t in data.get("tokens", [])
                       if t.get("sha256") and not t.get("revoked")]
        except Exception as e:
            log.error("cannot read token file (%s); keeping previous set", type(e).__name__)
            return
        self._entries, self._mtime = entries, mt
        log.info("loaded %d token hashes: %s", len(entries), ",".join(l for l, _ in entries))

    def check(self, token: str) -> str | None:
        """Return the label for a valid token (constant-time compare against every hash)."""
        self._maybe_reload()
        if not token:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        found = None
        for label, h in self._entries:
            if hmac.compare_digest(digest, h) and found is None:
                found = label
        return found

    def has_label(self, label: str) -> bool:
        self._maybe_reload()
        return any(l == label for l, _ in self._entries)

    @property
    def count(self) -> int:
        self._maybe_reload()
        return len(self._entries)


class RateLimiter:
    """Sliding 60-second window per (label, bucket)."""

    def __init__(self, per_min: int, ask_per_min: int):
        self.per_min = per_min
        self.ask_per_min = ask_per_min
        self.hits: dict[tuple[str, str], deque] = defaultdict(deque)

    def _take(self, key: tuple[str, str], limit: int, now: float) -> float:
        q = self.hits[key]
        while q and now - q[0] >= 60:
            q.popleft()
        if limit > 0 and len(q) >= limit:
            return 60 - (now - q[0])
        q.append(now)
        return 0.0

    def allow(self, label: str, is_ask: bool, now: float | None = None) -> tuple[bool, float, str]:
        now = now or time.monotonic()
        if is_ask:
            q = self.hits[(label, "ask")]
            while q and now - q[0] >= 60:
                q.popleft()
            if self.ask_per_min > 0 and len(q) >= self.ask_per_min:
                return False, 60 - (now - q[0]), "ask"
        wait = self._take((label, "all"), self.per_min, now)
        if wait:
            return False, wait, "all"
        if is_ask:
            self.hits[(label, "ask")].append(now)
        return True, 0.0, ""


def _json(status: int, body: dict, extra: list[tuple[bytes, bytes]] | None = None):
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(payload)).encode())]
    return status, headers + (extra or []), payload


def _tool_names(body: bytes) -> tuple[str, list[str]]:
    try:
        msg = json.loads(body or b"{}")
    except Exception:
        return "", []
    msgs = msg if isinstance(msg, list) else [msg]
    methods, tools = [], []
    for m in msgs:
        if isinstance(m, dict):
            methods.append(str(m.get("method", "")))
            if m.get("method") == "tools/call" and isinstance(m.get("params"), dict):
                tools.append(str(m["params"].get("name", "")))
    return ",".join(methods), tools


class AuthMiddleware:
    """ASGI middleware: Bearer auth on everything except /health, then per-token rate limit."""

    def __init__(self, app, store: TokenStore, limiter: RateLimiter, oauth=None):
        self.app, self.store, self.limiter, self.oauth = app, store, limiter, oauth
        if oauth is not None:
            from .oauth import OAUTH_PATHS
            self.open_paths = OPEN_PATHS | OAUTH_PATHS
        else:
            self.open_paths = OPEN_PATHS

    def _challenge(self, hdrs: dict, error: str | None, scope_needed: str | None = None) -> bytes:
        parts = ['Bearer realm="PeopleBalkans MCP"']
        if self.oauth is not None and self.oauth.is_public_host(hdrs.get("host", "")) and not hdrs.get("x-forwarded-prefix"):
            parts.append(f'resource_metadata="{self.oauth.resource_metadata_url()}"')
            parts.append('scope="pb.read pb.ask"' if not scope_needed else f'scope="{scope_needed}"')
        if error:
            parts.append(f'error="{error}"')
        return ", ".join(parts).encode()

    async def _send(self, send, status, headers, payload):
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": payload})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in self.open_paths or scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)
        hdrs = {k.decode().lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth = hdrs.get("authorization", "")
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        label, scopes, via = self.store.check(token), None, "static"
        if not label and self.oauth is not None and token:
            info = self.oauth.verify_access(token)
            if info:
                label, scopes, via = info["label"], set(info["scopes"]), "oauth"
        if not label:
            reason = "missing_token" if not token else "invalid_token"
            log.info("auth rejected (%s) path=%s", reason, scope.get("path"))
            st, h, p = _json(401, {"error": "unauthorized", "reason": reason, "hint": HINT},
                             [(b"www-authenticate", self._challenge(hdrs, None if not token else "invalid_token"))])
            return await self._send(send, st, h, p)
        # buffer the body (MCP requests are small, max 4 MB) to see whether it calls `ask`
        body, more = b"", True
        if scope.get("method") == "POST":
            while more:
                msg = await receive()
                body += msg.get("body", b"")
                more = msg.get("more_body", False)
                if len(body) > 4 * 1024 * 1024:
                    st, h, p = _json(413, {"error": "payload_too_large"})
                    return await self._send(send, st, h, p)
        methods, tools = _tool_names(body)
        if scopes is not None:
            need = "pb.ask" if "ask" in tools else "pb.read"
            if need not in scopes:
                log.info("insufficient scope token=%s need=%s", label, need)
                st, h, p = _json(403, {"error": "insufficient_scope", "required_scope": need,
                                       "hint": f"reconnect the connector and grant {need}"},
                                 [(b"www-authenticate", self._challenge(hdrs, "insufficient_scope", need))])
                return await self._send(send, st, h, p)
        ok, wait, bucket = self.limiter.allow(label, "ask" in tools)
        if not ok:
            log.info("rate limited token=%s bucket=%s", label, bucket)
            lim = self.limiter.ask_per_min if bucket == "ask" else self.limiter.per_min
            st, h, p = _json(429, {"error": "rate_limited", "bucket": bucket, "limit_per_min": lim,
                                   "retry_after_s": int(wait) + 1,
                                   "hint": f"limit is {lim} requests per minute per token" + (" for ask" if bucket == "ask" else "")},
                             [(b"retry-after", str(int(wait) + 1).encode())])
            return await self._send(send, st, h, p)
        if methods:
            log.info("token=%s via=%s %s%s", label, via, methods, f" tool={','.join(tools)}" if tools else "")
        scope = dict(scope)
        scope.setdefault("state", {})
        scope["state"] = dict(scope["state"], token_label=label, auth_via=via)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay if scope.get("method") == "POST" else receive, send)
