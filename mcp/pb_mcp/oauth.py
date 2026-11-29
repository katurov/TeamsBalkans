"""Embedded OAuth 2.1 authorization server for the PeopleBalkans MCP (resource = <base>/mcp).

* No user accounts: on /authorize the person pastes the static token the owner gave them (pb-XX);
  the grant is bound to that token's *label*.  Revoking the static token (manage_tokens.py revoke)
  kills every OAuth access/refresh token of that label immediately (checked on every use).
* RFC 8414 / OIDC discovery, RFC 9728 protected-resource metadata, RFC 7591 open DCR (redirect URIs
  must match PB_OAUTH_REDIRECT_ALLOWLIST), PKCE S256 only, RFC 9207 `iss` on every authorization
  response, RFC 8707 `resource`, RFC 7009 revocation.
* Platform-issued clients: Gemini may call /authorize with a client_id issued by Google and no prior
  /register.  It is accepted only with a Google user-bound redirect URI
  (https://<PB_OAUTH_AUTO_CLIENT_HOSTS>/r/user_bound_custom-mcp-<id>) and stored as a public client bound
  to that one redirect URI after the user approves with a valid static token.
* Access token 1 h, refresh token 30 days with rotation and replay detection (re-use of a rotated
  refresh token revokes the whole grant).  Exception: clients whose redirect URIs are on
  PB_OAUTH_PERSISTENT_REFRESH_HOSTS (Google/Gemini) get "persistent linking" — the same refresh
  token is returned and its expiry is extended (Google's documented requirement).
* SQLite, only SHA-256 hashes of codes/tokens/secrets are stored.  Nothing secret is ever logged.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from urllib.parse import urlencode, urlsplit, parse_qsl, urlunsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

log = logging.getLogger("pb_mcp.oauth")

SCOPES = {"pb.read": "Чтение: поиск, профили, события, связи, доклады, SPARQL",
          "pb.ask": "Вопросы к LLM (инструмент ask, тратит токены модели)"}
EXTRA_SCOPES = {"offline_access"}          # accepted (Claude appends it), refresh tokens are always issued
DEFAULT_SCOPES = ["pb.read", "pb.ask"]

DEFAULT_REDIRECT_ALLOWLIST = ",".join([
    # Google / Gemini: developers.google.com/connected-apps/mcp/oauth
    "https://oauth-redirect.googleusercontent.com/r/*",
    "https://oauth-redirect-sandbox.googleusercontent.com/r/*",
    "https://oauth-redirect-test.googleusercontent.com/r/*",
    "https://oauth-redirect.googleusercontent.com/a/*",
    "https://oauth-redirect-sandbox.googleusercontent.com/a/*",
    "https://oauth-redirect-test.googleusercontent.com/a/*",
    # Claude (claude.ai / Desktop / mobile): claude.com/docs/connectors/building/authentication
    "https://claude.ai/api/mcp/auth_callback",
    # ChatGPT: developers.openai.com (apps/plugins auth): stable + legacy per-connector callback
    "https://chatgpt.com/connector_platform_oauth_redirect",
    "https://chatgpt.com/connector/oauth/*",
    # loopback (Claude Code, MCP Inspector, local tests)
    "http://localhost:*/callback",
    "http://127.0.0.1:*/callback",
])
DEFAULT_PERSISTENT_HOSTS = ("oauth-redirect.googleusercontent.com,oauth-redirect-sandbox.googleusercontent.com,"
                            "oauth-redirect-test.googleusercontent.com")

# Gemini (Google account linking) may start /authorize with a client_id issued by Google itself, without calling
# /register first.  Such a client is accepted only when its redirect_uri is a Google user-bound relay URL on one of
# these hosts (https, exact host, path /r/user_bound_custom-mcp-<id>, no query or fragment); it is stored as a public
# client bound to that single redirect_uri once the user approves with a valid static token.
DEFAULT_AUTO_CLIENT_HOSTS = DEFAULT_PERSISTENT_HOSTS
AUTO_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
AUTO_CLIENT_PATH_RE = re.compile(r"^/r/user_bound_custom-mcp-[A-Za-z0-9_-]{1,128}$")
AUTO_CLIENT_NAME = "Google Gemini (custom app)"

OAUTH_PATHS = {"/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp",
               "/.well-known/openid-configuration", "/.well-known/openid-configuration/mcp",
               "/mcp/.well-known/openid-configuration",
               "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp",
               "/register", "/authorize", "/token", "/revoke"}


def _h(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _env(name, default=""):
    return os.environ.get(name, default).strip()


# --------------------------------------------------------------------------- redirect allowlist
class RedirectPolicy:
    """Patterns like https://host/path/* or http://localhost:*/callback.  Compared component-wise:
    scheme and host exactly, port exactly or '*' (digits), path with '*' = any suffix chars.
    URIs with userinfo or fragment are refused."""

    def __init__(self, patterns: str):
        self.patterns = []
        for p in [x.strip() for x in patterns.split(",") if x.strip()]:
            u = urlsplit(p.replace(":*", ":0", 1) if "://" in p and ":*" in p.split("/", 3)[2] else p)
            wild_port = ":*" in p.split("/", 3)[2]
            self.patterns.append((p, u.scheme, (u.hostname or "").lower(), None if wild_port else u.port, u.path or "/"))

    @staticmethod
    def _path_match(pat: str, path: str) -> bool:
        if "*" not in pat:
            return pat == path
        pre, _, suf = pat.partition("*")
        return path.startswith(pre) and path.endswith(suf) and len(path) > len(pre) + len(suf) and ".." not in path

    def allowed(self, uri: str) -> bool:
        try:
            u = urlsplit(uri)
            port = u.port
        except ValueError:
            return False
        if not u.scheme or not u.hostname or u.fragment or "@" in u.netloc or u.scheme not in ("https", "http"):
            return False
        host = u.hostname.lower()
        for _, sch, phost, pport, ppath in self.patterns:
            if sch != u.scheme or phost != host:
                continue
            if pport is not None and pport != port:
                continue
            if pport is None and port is None and sch == "http":
                continue  # wildcard-port patterns need an explicit port
            if self._path_match(ppath, u.path or "/"):
                return True
        return False


# --------------------------------------------------------------------------- brute-force guard
class FailureGuard:
    """Failed static-token submissions: per IP and globally (sliding window)."""

    def __init__(self, per_ip=5, global_=30, window=600):
        self.per_ip, self.global_, self.window = per_ip, global_, window
        self.ip: dict[str, deque] = defaultdict(deque)
        self.all: deque = deque()

    def _trim(self, q, now):
        while q and now - q[0] >= self.window:
            q.popleft()

    def blocked(self, ip: str, now=None) -> int:
        now = now or time.monotonic()
        q = self.ip[ip]
        self._trim(q, now)
        self._trim(self.all, now)
        if len(q) >= self.per_ip:
            return int(self.window - (now - q[0])) + 1
        if len(self.all) >= self.global_:
            return int(self.window - (now - self.all[0])) + 1
        return 0

    def fail(self, ip: str, now=None):
        now = now or time.monotonic()
        self.ip[ip].append(now)
        self.all.append(now)


class SimpleRate:
    def __init__(self, limit, window):
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


# --------------------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
  client_id TEXT PRIMARY KEY, secret_hash TEXT, name TEXT, redirect_uris TEXT NOT NULL,
  auth_method TEXT NOT NULL, source TEXT NOT NULL, created INTEGER NOT NULL, last_used INTEGER);
CREATE TABLE IF NOT EXISTS grants (
  grant_id TEXT PRIMARY KEY, client_id TEXT NOT NULL, label TEXT NOT NULL, scopes TEXT NOT NULL,
  resource TEXT, created INTEGER NOT NULL, last_used INTEGER, revoked INTEGER);
CREATE TABLE IF NOT EXISTS codes (
  code_hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
  challenge TEXT NOT NULL, scopes TEXT NOT NULL, resource TEXT, expires INTEGER NOT NULL, used INTEGER);
CREATE TABLE IF NOT EXISTS tokens (
  token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, grant_id TEXT NOT NULL, client_id TEXT NOT NULL,
  label TEXT NOT NULL, scopes TEXT NOT NULL, resource TEXT, created INTEGER NOT NULL, expires INTEGER NOT NULL,
  revoked INTEGER);
CREATE INDEX IF NOT EXISTS tokens_grant ON tokens(grant_id);
CREATE INDEX IF NOT EXISTS grants_label ON grants(label);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        r = self.q(sql, args)
        return r[0] if r else None

    def tx(self, fn):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                out = fn(self.db)
                self.db.execute("COMMIT")
                return out
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    # ---- admin helpers (scripts/oauth_admin.py)
    def revoke_label(self, label: str) -> int:
        now = int(time.time())

        def f(db):
            n = db.execute("UPDATE grants SET revoked=? WHERE label=? AND revoked IS NULL", (now, label)).rowcount
            db.execute("UPDATE tokens SET revoked=? WHERE label=? AND revoked IS NULL", (now, label))
            return n
        return self.tx(f)

    def revoke_grant(self, grant_id: str) -> int:
        now = int(time.time())

        def f(db):
            n = db.execute("UPDATE grants SET revoked=? WHERE grant_id=? AND revoked IS NULL", (now, grant_id)).rowcount
            db.execute("UPDATE tokens SET revoked=? WHERE grant_id=? AND revoked IS NULL", (now, grant_id))
            return n
        return self.tx(f)

    def delete_client(self, client_id: str) -> int:
        def f(db):
            gids = [r[0] for r in db.execute("SELECT grant_id FROM grants WHERE client_id=?", (client_id,))]
            for g in gids:
                db.execute("DELETE FROM tokens WHERE grant_id=?", (g,))
            db.execute("DELETE FROM codes WHERE client_id=?", (client_id,))
            db.execute("DELETE FROM grants WHERE client_id=?", (client_id,))
            return db.execute("DELETE FROM clients WHERE client_id=?", (client_id,)).rowcount
        return self.tx(f)

    def cleanup(self, unused_dcr_days: int = 7, keep_revoked_days: int = 30) -> dict:
        now = int(time.time())
        old = now - unused_dcr_days * 86400
        keep = now - keep_revoked_days * 86400

        def f(db):
            out = {}
            out["codes"] = db.execute("DELETE FROM codes WHERE expires<?", (now - 3600,)).rowcount
            out["tokens"] = db.execute("DELETE FROM tokens WHERE expires<? OR (revoked IS NOT NULL AND revoked<?)",
                                       (now - 86400, keep)).rowcount
            out["grants"] = db.execute(
                "DELETE FROM grants WHERE (revoked IS NOT NULL AND revoked<?) OR "
                "(grant_id NOT IN (SELECT grant_id FROM tokens) AND created<? AND grant_id NOT IN (SELECT grant_id FROM codes))",
                (keep, now - 86400)).rowcount
            out["dcr_clients"] = db.execute(
                "DELETE FROM clients WHERE source IN ('dcr','auto') AND COALESCE(last_used, created)<? "
                "AND client_id NOT IN (SELECT client_id FROM grants WHERE revoked IS NULL)", (old,)).rowcount
            return out
        return self.tx(f)


# --------------------------------------------------------------------------- the server
class OAuthError(Exception):
    def __init__(self, error, desc, status=400):
        super().__init__(desc)
        self.error, self.desc, self.status = error, desc, status


class OAuthServer:
    ACCESS_TTL = 3600
    REFRESH_TTL = 30 * 86400
    CODE_TTL = 600
    FORM_TTL = 900

    def __init__(self, token_store, base_url: str | None = None, db_path: str | None = None,
                 redirect_allowlist: str | None = None, persistent_hosts: str | None = None,
                 secret: bytes | None = None, failure_guard: FailureGuard | None = None,
                 auto_client_hosts: str | None = None):
        self.static = token_store
        self.base = (base_url or _env("PB_PUBLIC_BASE_URL", "https://teamsbalkans.teamof.top")).rstrip("/")
        self.issuer = self.base
        self.resource = self.base + "/mcp"
        self.public_host = (urlsplit(self.base).hostname or "").lower()
        self.enabled = bool(self.base)
        self.db = Store(db_path or _env("PB_OAUTH_DB", "/var/lib/pb-oauth/oauth.sqlite"))
        self.policy = RedirectPolicy(redirect_allowlist if redirect_allowlist is not None
                                     else _env("PB_OAUTH_REDIRECT_ALLOWLIST", DEFAULT_REDIRECT_ALLOWLIST))
        self.persistent_hosts = {h.strip().lower() for h in
                                 (persistent_hosts if persistent_hosts is not None
                                  else _env("PB_OAUTH_PERSISTENT_REFRESH_HOSTS", DEFAULT_PERSISTENT_HOSTS)).split(",") if h.strip()}
        self.auto_hosts = {h.strip().lower() for h in
                           (auto_client_hosts if auto_client_hosts is not None
                            else _env("PB_OAUTH_AUTO_CLIENT_HOSTS", DEFAULT_AUTO_CLIENT_HOSTS)).split(",") if h.strip()}
        self.secret = secret or self._load_secret()
        self.guard = failure_guard or FailureGuard(int(_env("PB_OAUTH_FAILS_PER_IP", "5")),
                                                   int(_env("PB_OAUTH_FAILS_GLOBAL", "30")), 600)
        self.dcr_rate = SimpleRate(int(_env("PB_OAUTH_DCR_PER_HOUR", "30")), 3600)
        self.token_rate = SimpleRate(120, 60)
        self._last_cleanup = 0.0

    def _load_secret(self) -> bytes:
        env = _env("PB_OAUTH_SECRET")
        if env:
            return env.encode()
        p = os.path.join(os.path.dirname(self.db.path) or ".", "form_secret.key")
        try:
            return open(p, "rb").read()
        except FileNotFoundError:
            s = secrets.token_bytes(32)
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(s)
            return s

    # ---- metadata
    def as_metadata(self) -> dict:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.base}/authorize",
            "token_endpoint": f"{self.base}/token",
            "registration_endpoint": f"{self.base}/register",
            "revocation_endpoint": f"{self.base}/revoke",
            "scopes_supported": list(SCOPES) + sorted(EXTRA_SCOPES),
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "client_id_metadata_document_supported": False,
            "service_documentation": f"{self.base}/",
        }

    def prm(self) -> dict:
        return {"resource": self.resource, "authorization_servers": [self.issuer],
                "scopes_supported": list(SCOPES), "bearer_methods_supported": ["header"],
                "resource_name": "PeopleBalkans MCP", "resource_documentation": f"{self.base}/"}

    def resource_metadata_url(self) -> str:
        return f"{self.base}/.well-known/oauth-protected-resource/mcp"

    def is_public_host(self, host: str) -> bool:
        return host.split(":")[0].lower() == self.public_host

    # ---- helpers
    def _ok_resource(self, r: str | None) -> bool:
        return r in (None, "", self.resource, self.base, self.base + "/", self.resource + "/")

    @staticmethod
    def _scopes(raw: str | None) -> list[str]:
        req = [s for s in (raw or "").split() if s]
        known = [s for s in SCOPES if s in req]
        return known or list(DEFAULT_SCOPES)

    def _client(self, client_id: str):
        return self.db.one("SELECT * FROM clients WHERE client_id=?", (client_id or "",))

    def _auto_client(self, client_id: str, ru: str) -> dict | None:
        """A not-yet-stored platform-issued client (see DEFAULT_AUTO_CLIENT_HOSTS), or None."""
        cid = str(client_id or "")
        if not self.auto_hosts or not AUTO_CLIENT_ID_RE.match(cid) or cid.startswith("pbc_"):
            return None
        try:
            u = urlsplit(str(ru or ""))
            port = u.port
        except ValueError:
            return None
        if (u.scheme != "https" or (u.hostname or "").lower() not in self.auto_hosts or port is not None
                or "@" in u.netloc or u.query or u.fragment or not AUTO_CLIENT_PATH_RE.match(u.path or "")):
            return None
        if not self.policy.allowed(ru):
            return None
        return {"client_id": cid, "secret_hash": None, "name": AUTO_CLIENT_NAME, "redirect_uris": json.dumps([ru]),
                "auth_method": "none", "source": "auto", "created": None, "last_used": None}

    def _client_or_auto(self, client_id: str, ru: str):
        return self._client(client_id) or self._auto_client(client_id, ru)

    def _is_static_token(self, value) -> str | None:
        """Label if `value` is a valid static access token (someone pasted it into a Client ID/Secret field)."""
        v = str(value or "").strip()
        return self.static.check(v) if v and not v.startswith("pbc_") else None

    @staticmethod
    def _cid_for_log(cid) -> str:
        """Known-format client IDs are logged as is; anything else only as length + SHA-256 prefix."""
        c = str(cid or "")
        if re.fullmatch(r"pbc_[0-9a-f]{32}", c) or c.startswith("https://"):
            return c[:200]
        return f"<len={len(c)} sha256:{hashlib.sha256(c.encode('utf-8', 'replace')).hexdigest()[:4]}>"

    def _client_allows(self, client_row, ru: str) -> bool:
        if not ru or not self.policy.allowed(ru):
            return False
        uris = json.loads(client_row["redirect_uris"])
        if ru in uris:
            return True
        pats = [u for u in uris if "*" in u]
        return client_row["source"] == "manual" and bool(pats) and RedirectPolicy(",".join(pats)).allowed(ru)

    def _persistent(self, client_row) -> bool:
        uris = json.loads(client_row["redirect_uris"])
        return bool(uris) and all((urlsplit(u).hostname or "").lower() in self.persistent_hosts for u in uris)

    def _sign(self, payload: dict) -> str:
        raw = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
        sig = _b64(hmac.new(self.secret, b"req." + raw.encode(), hashlib.sha256).digest())
        return f"{raw}.{sig}"

    def _unsign(self, blob: str) -> dict | None:
        try:
            raw, sig = blob.split(".", 1)
            exp = _b64(hmac.new(self.secret, b"req." + raw.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(exp, sig):
                return None
            d = json.loads(_unb64(raw))
            return d if d.get("exp", 0) > time.time() else None
        except Exception:
            return None

    def _csrf_for(self, cookie: str) -> str:
        return _b64(hmac.new(self.secret, b"csrf." + cookie.encode(), hashlib.sha256).digest())

    def _maybe_cleanup(self):
        if time.time() - self._last_cleanup > 3600:
            self._last_cleanup = time.time()
            try:
                res = self.db.cleanup(int(_env("PB_OAUTH_DCR_UNUSED_DAYS", "7")))
                if any(res.values()):
                    log.info("oauth cleanup %s", res)
            except Exception as e:
                log.warning("oauth cleanup failed: %s", type(e).__name__)

    # ---- access-token check used by AuthMiddleware
    def verify_access(self, token: str) -> dict | None:
        if not token or not token.startswith("pbat_"):
            return None
        row = self.db.one("SELECT * FROM tokens WHERE token_hash=? AND kind='access'", (_h(token),))
        now = int(time.time())
        if not row or row["revoked"] or row["expires"] < now:
            return None
        if not self.static.has_label(row["label"]):
            return None  # static token revoked -> all its OAuth tokens are dead
        return {"label": row["label"], "scopes": row["scopes"].split(), "client_id": row["client_id"],
                "grant_id": row["grant_id"]}

    # ---- issue tokens
    def _issue(self, db, grant_id, client_id, label, scopes, resource, refresh: str | None = None):
        now = int(time.time())
        at = "pbat_" + secrets.token_urlsafe(32)
        db.execute("INSERT INTO tokens VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                   (_h(at), "access", grant_id, client_id, label, scopes, resource, now, now + self.ACCESS_TTL))
        if refresh is None:
            refresh = "pbrt_" + secrets.token_urlsafe(32)
            db.execute("INSERT INTO tokens VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                       (_h(refresh), "refresh", grant_id, client_id, label, scopes, resource, now, now + self.REFRESH_TTL))
        db.execute("UPDATE grants SET last_used=? WHERE grant_id=?", (now, grant_id))
        db.execute("UPDATE clients SET last_used=? WHERE client_id=?", (now, client_id))
        return {"access_token": at, "token_type": "Bearer", "expires_in": self.ACCESS_TTL,
                "refresh_token": refresh, "scope": scopes}

    # ======================================================================= HTTP endpoints
    @staticmethod
    def _client_ip(request: Request) -> str:
        """Real client IP.  The app listens on 127.0.0.1 only, so requests come from nginx, which overwrites
        X-Real-IP with $remote_addr (cannot be spoofed by the client).  Without it fall back to the peer address
        (uvicorn already resolved X-Forwarded-For from the trusted 127.0.0.1 proxy, taking the right-most hop)."""
        xr = request.headers.get("x-real-ip", "").strip()
        if xr:
            return xr
        return (request.client.host if request.client else "") or "?"

    @staticmethod
    def _nostore(resp: Response) -> Response:
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Pragma"] = "no-cache"
        return resp

    def _err(self, e: OAuthError, extra_headers=None):
        r = JSONResponse({"error": e.error, "error_description": e.desc}, status_code=e.status, headers=extra_headers)
        return self._nostore(r)

    async def handle(self, request: Request) -> Response:
        path = request.url.path
        if request.method == "OPTIONS":
            return self._cors(Response(status_code=204))
        try:
            if path in ("/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server/mcp",
                        "/.well-known/openid-configuration", "/.well-known/openid-configuration/mcp",
                        "/mcp/.well-known/openid-configuration"):
                return self._cors(JSONResponse(self.as_metadata()))
            if path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
                return self._cors(JSONResponse(self.prm()))
            if path == "/register" and request.method == "POST":
                return self._cors(await self.register(request))
            if path == "/authorize" and request.method == "GET":
                return await self.authorize_get(request)
            if path == "/authorize" and request.method == "POST":
                return await self.authorize_post(request)
            if path == "/token" and request.method == "POST":
                return self._cors(await self.token(request))
            if path == "/revoke" and request.method == "POST":
                return self._cors(await self.revoke(request))
        except OAuthError as e:
            return self._cors(self._err(e))
        return JSONResponse({"error": "not_found"}, status_code=404 if request.method == "GET" else 405)

    @staticmethod
    def _cors(resp: Response) -> Response:
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type, MCP-Protocol-Version"
        return resp

    # ---- RFC 7591
    async def register(self, request: Request) -> Response:
        ip = self._client_ip(request)
        if not self.dcr_rate.allow(ip):
            raise OAuthError("invalid_client_metadata", "too many registrations, try later", 429)
        try:
            meta = await request.json()
            assert isinstance(meta, dict)
        except Exception:
            raise OAuthError("invalid_client_metadata", "body must be a JSON object")
        uris = meta.get("redirect_uris")
        if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris) or len(uris) > 10:
            raise OAuthError("invalid_redirect_uri", "redirect_uris must be a non-empty list")
        bad = [u for u in uris if not self.policy.allowed(u)]
        if bad:
            log.info("dcr rejected redirect host(s)=%s ip=%s", ",".join({urlsplit(u).netloc for u in bad})[:200], ip)
            raise OAuthError("invalid_redirect_uri", "redirect_uri is not on this server's allowlist")
        method = meta.get("token_endpoint_auth_method") or "client_secret_basic"
        if method not in ("none", "client_secret_post", "client_secret_basic"):
            raise OAuthError("invalid_client_metadata", "unsupported token_endpoint_auth_method")
        gts = meta.get("grant_types") or ["authorization_code", "refresh_token"]
        if not set(gts) <= {"authorization_code", "refresh_token"}:
            raise OAuthError("invalid_client_metadata", "unsupported grant_types")
        rts = meta.get("response_types") or ["code"]
        if rts != ["code"]:
            raise OAuthError("invalid_client_metadata", "only response_type=code")
        name = str(meta.get("client_name") or "")[:100]
        cid = "pbc_" + uuid.uuid4().hex
        secret = None if method == "none" else "pbcs_" + secrets.token_urlsafe(32)
        now = int(time.time())
        self.db.q("INSERT INTO clients VALUES (?,?,?,?,?,?,?,NULL)",
                  (cid, _h(secret) if secret else None, name, json.dumps(uris), method, "dcr", now))
        log.info("dcr client registered id=%s name=%r method=%s hosts=%s", cid, name[:40], method,
                 ",".join(sorted({urlsplit(u).netloc for u in uris})))
        self._maybe_cleanup()
        out = {"client_id": cid, "client_id_issued_at": now, "client_name": name, "redirect_uris": uris,
               "grant_types": gts, "response_types": ["code"], "token_endpoint_auth_method": method,
               "scope": " ".join(SCOPES)}
        if secret:
            out.update(client_secret=secret, client_secret_expires_at=0)
        return self._nostore(JSONResponse(out, status_code=201))

    def create_manual_client(self, name: str, redirect_uris: list[str], public: bool = False) -> tuple[str, str | None]:
        bad = [u for u in redirect_uris if not self.policy.allowed(u.replace("*", "x"))]
        if bad:
            raise ValueError(f"redirect URI not on allowlist: {bad}")
        cid = "pbc_" + uuid.uuid4().hex
        secret = None if public else "pbcs_" + secrets.token_urlsafe(32)
        self.db.q("INSERT INTO clients VALUES (?,?,?,?,?,?,?,NULL)",
                  (cid, _h(secret) if secret else None, name[:100], json.dumps(redirect_uris),
                   "none" if public else "client_secret_post", "manual", int(time.time())))
        return cid, secret

    # ---- authorization endpoint
    def _redirect(self, uri, params: dict) -> Response:
        params = {k: v for k, v in params.items() if v is not None}
        params["iss"] = self.issuer
        u = urlsplit(uri)
        q = parse_qsl(u.query, keep_blank_values=True) + list(params.items())
        return self._nostore(RedirectResponse(urlunsplit((u.scheme, u.netloc, u.path, urlencode(q), "")), status_code=302))

    def _error_page(self, msg: str, status=400) -> Response:
        return self._page(f"<h1>Ошибка авторизации</h1><p>{html.escape(msg)}</p>", status)

    def _page(self, body: str, status=200, cookie: tuple[str, str] | None = None) -> Response:
        doc = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PeopleBalkans — доступ</title>
<style>body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:560px;margin:40px auto;padding:0 16px;color:#1d1d1f}}
.card{{border:1px solid #ddd;border-radius:12px;padding:20px 24px}}code{{background:#f3f3f3;padding:1px 5px;border-radius:4px}}
.warn{{background:#fff4e5;border:1px solid #f0b46c;padding:10px 12px;border-radius:8px}}
input[type=password]{{width:100%;padding:10px;font-size:16px;box-sizing:border-box;margin:6px 0 14px}}
button{{padding:10px 18px;font-size:15px;border-radius:8px;border:1px solid #888;cursor:pointer;margin-right:8px}}
button.primary{{background:#1a73e8;color:#fff;border-color:#1a73e8}}li{{margin:4px 0}}</style></head>
<body><div class="card">{body}</div></body></html>"""
        r = HTMLResponse(doc, status_code=status)
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        r.headers["Referrer-Policy"] = "no-referrer"
        if cookie:
            r.set_cookie(cookie[0], cookie[1], max_age=self.FORM_TTL, httponly=True, secure=self.base.startswith("https"),
                         samesite="lax", path="/authorize")
        return self._nostore(r)

    def _validate_authz(self, p: dict):
        """Returns (client_row, redirect_uri) or raises: ('page', msg) or ('redirect', error, desc)."""
        lab = self._is_static_token(p.get("client_id"))
        if lab:
            log.warning("authorize: a static access token (label=%s) was sent as client_id; refused, not stored", lab)
            raise _PageErr("В поле Client ID вставлен ваш токен доступа. Удалите приложение в клиенте и добавьте заново, "
                           "оставив Client ID и Client secret пустыми; токен вводится только на этой странице. "
                           "Сообщите владельцу сервера: этот токен нужно заменить.")
        client = self._client_or_auto(p.get("client_id", ""), p.get("redirect_uri", ""))
        if not client:
            log.info("authorize unknown client id=%s redirect_host=%s", self._cid_for_log(p.get("client_id", "")),
                     (urlsplit(str(p.get("redirect_uri", ""))).netloc or "-")[:80])
            raise _PageErr("Неизвестный client_id. Переподключите коннектор (клиент мог быть удалён).")
        uris = json.loads(client["redirect_uris"])
        ru = p.get("redirect_uri") or (uris[0] if len(uris) == 1 and "*" not in uris[0] else "")
        if not self._client_allows(client, ru):
            raise _PageErr("redirect_uri не совпадает с зарегистрированным для клиента или не разрешён.")
        if p.get("response_type") != "code":
            raise _RedirErr(ru, "unsupported_response_type", "only response_type=code")
        ch, m = p.get("code_challenge", ""), p.get("code_challenge_method", "")
        if not ch or m != "S256" or not (43 <= len(ch) <= 128):
            raise _RedirErr(ru, "invalid_request", "PKCE with code_challenge_method=S256 is required")
        if not self._ok_resource(p.get("resource")):
            raise _RedirErr(ru, "invalid_target", "unknown resource")
        return client, ru

    async def authorize_get(self, request: Request) -> Response:
        p = dict(request.query_params)
        try:
            client, ru = self._validate_authz(p)
        except _PageErr as e:
            return self._error_page(str(e))
        except _RedirErr as e:
            return self._redirect(e.uri, {"error": e.error, "error_description": e.desc, "state": p.get("state")})
        scopes = self._scopes(p.get("scope"))
        req = self._sign({"cid": client["client_id"], "ru": ru, "st": p.get("state"), "ch": p["code_challenge"],
                          "sc": scopes, "rs": p.get("resource") or self.resource, "exp": int(time.time()) + self.FORM_TTL})
        cookie = secrets.token_urlsafe(24)
        return self._consent_page(client, ru, scopes, req, cookie)

    def _consent_page(self, client, ru, scopes, req, cookie, error: str = "", status=200):
        host = urlsplit(ru).netloc
        all_loop = all((urlsplit(u).hostname or "") in ("localhost", "127.0.0.1", "::1")
                       for u in json.loads(client["redirect_uris"]))
        name = client["name"] or "(без имени)"
        scope_items = "".join(
            f'<li><label><input type="checkbox" name="scope" value="{s}" {"checked" if s in scopes else ""}'
            f'{" disabled checked" if s == "pb.read" else ""}> <code>{s}</code> — {html.escape(SCOPES[s])}</label></li>'
            for s in SCOPES if s in scopes or s == "pb.read")
        warn = ('<p class="warn">Внимание: этот клиент получает ответ только на локальный адрес (localhost). '
                'Разрешайте, только если вы сами запускаете этот клиент на своём компьютере.</p>') if all_loop else ""
        src = {"manual": "зарегистрирован вручную владельцем",
               "auto": "идентификатор выдан Google, ответ уходит только на адрес Google для вашего аккаунта"}.get(
            client["source"], "зарегистрировался автоматически (DCR)")
        err = f'<p class="warn">{html.escape(error)}</p>' if error else ""
        body = f"""<h1>Доступ к PeopleBalkans MCP</h1>
<p>Приложение <b>{html.escape(name)}</b> ({src}) просит доступ к базе PeopleBalkans.</p>
<p>После разрешения вы будете перенаправлены на <b><code>{html.escape(host)}</code></b>.
Если вы не узнаёте этот адрес — нажмите «Отклонить».</p>{warn}
<form method="post" action="/authorize" autocomplete="off">
<input type="hidden" name="req" value="{html.escape(req)}">
<input type="hidden" name="csrf" value="{self._csrf_for(cookie)}">
<p><b>Разрешения:</b></p><ul>{scope_items}</ul>
<input type="hidden" name="scope" value="pb.read">
{err}
<label for="t"><b>Ваш токен доступа</b> (выдан владельцем сервера):</label>
<input id="t" type="password" name="token" autocomplete="off" spellcheck="false">
<button class="primary" type="submit" name="action" value="allow">Разрешить</button>
<button type="submit" name="action" value="deny">Отклонить</button>
</form>"""
        return self._page(body, status, cookie=("pb_csrf", cookie))

    async def authorize_post(self, request: Request) -> Response:
        ip = self._client_ip(request)
        origin = request.headers.get("origin")
        if origin and origin != "null" and origin.rstrip("/") != self.base and not self.is_public_host(urlsplit(origin).netloc or ""):
            return self._error_page("Запрос отклонён (неверный Origin).", 403)
        form = await request.form()
        cookie = request.cookies.get("pb_csrf", "")
        if not cookie or not hmac.compare_digest(self._csrf_for(cookie), str(form.get("csrf", ""))):
            return self._error_page("Форма устарела или открыта не из этого браузера (CSRF). Начните подключение заново.", 403)
        req = self._unsign(str(form.get("req", "")))
        if not req:
            return self._error_page("Форма устарела (больше 15 минут). Начните подключение заново.")
        client = self._client_or_auto(req["cid"], req["ru"])
        if not client or not self._client_allows(client, req["ru"]):
            return self._error_page("Клиент больше не зарегистрирован.")
        ru, state = req["ru"], req.get("st")
        if form.get("action") != "allow":
            log.info("authorize denied by user client=%s", client["client_id"])
            return self._redirect(ru, {"error": "access_denied", "error_description": "user denied access", "state": state})
        wait = self.guard.blocked(ip)
        if wait:
            log.warning("authorize locked ip=%s for %ss", ip, wait)
            return self._consent_page(client, ru, req["sc"], self._sign(req), cookie,
                                      f"Слишком много неверных попыток. Повторите через {wait // 60 + 1} мин.", 429)
        label = self.static.check(str(form.get("token", "")).strip())
        if not label:
            self.guard.fail(ip)
            log.info("authorize bad token ip=%s client=%s", ip, client["client_id"])
            import asyncio
            await asyncio.sleep(0.5)
            return self._consent_page(client, ru, req["sc"], self._sign(req), cookie,
                                      "Неверный или отозванный токен.", 401)
        chosen = {str(s) for s in form.getlist("scope")} | {"pb.read"}
        scopes = " ".join(s for s in SCOPES if s in chosen and s in req["sc"])
        code = secrets.token_urlsafe(32)
        gid = "g_" + uuid.uuid4().hex[:20]
        now = int(time.time())

        def f(db):
            if client["source"] == "auto" and client["created"] is None:
                db.execute("INSERT OR IGNORE INTO clients VALUES (?,?,?,?,?,?,?,NULL)",
                           (client["client_id"], None, client["name"], client["redirect_uris"], "none", "auto", now))
            db.execute("INSERT INTO grants VALUES (?,?,?,?,?,?,NULL,NULL)", (gid, client["client_id"], label, scopes, req["rs"], now))
            db.execute("INSERT INTO codes VALUES (?,?,?,?,?,?,?,?,NULL)",
                       (_h(code), gid, client["client_id"], ru, req["ch"], scopes, req["rs"], now + self.CODE_TTL))
        self.db.tx(f)
        log.info("authorize granted label=%s client=%s scopes=%s grant=%s", label, client["client_id"], scopes, gid)
        resp = self._redirect(ru, {"code": code, "state": state})
        resp.delete_cookie("pb_csrf", path="/authorize")
        return resp

    # ---- token endpoint
    async def _client_auth(self, request: Request, form) -> sqlite3.Row:
        cid, sec = form.get("client_id"), form.get("client_secret")
        auth = request.headers.get("authorization", "")
        if auth[:6].lower() == "basic ":
            try:
                from urllib.parse import unquote
                u, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
                cid, sec = unquote(u), unquote(pw)
            except Exception:
                raise OAuthError("invalid_client", "bad basic auth", 401)
        if self._is_static_token(cid) or self._is_static_token(sec):
            log.warning("token: a static access token was sent as client credentials; refused")
            raise OAuthError("invalid_client", "client credentials must not be an access token", 401)
        client = self._client(str(cid or ""))
        if not client:
            log.info("token: unknown client id=%s", self._cid_for_log(cid))
            raise OAuthError("invalid_client", "unknown client", 401)
        if client["secret_hash"]:
            if not sec or not hmac.compare_digest(_h(str(sec)), client["secret_hash"]):
                raise OAuthError("invalid_client", "client authentication failed", 401)
        return client

    async def token(self, request: Request) -> Response:
        if not self.token_rate.allow(self._client_ip(request)):
            raise OAuthError("slow_down", "too many requests", 429)
        form = await request.form()
        client = await self._client_auth(request, form)
        gt = form.get("grant_type")
        if gt == "authorization_code":
            return self._nostore(JSONResponse(self._code_grant(client, form)))
        if gt == "refresh_token":
            return self._nostore(JSONResponse(self._refresh_grant(client, form)))
        raise OAuthError("unsupported_grant_type", "grant_type must be authorization_code or refresh_token")

    def _code_grant(self, client, form) -> dict:
        code, verifier = str(form.get("code", "")), str(form.get("code_verifier", ""))
        now = int(time.time())

        def f(db):
            row = db.execute("SELECT * FROM codes WHERE code_hash=?", (_h(code),)).fetchone()
            if not row or row["client_id"] != client["client_id"]:
                raise OAuthError("invalid_grant", "invalid authorization code")
            if row["used"]:
                # code replay: kill everything issued from it
                db.execute("UPDATE grants SET revoked=? WHERE grant_id=?", (now, row["grant_id"]))
                db.execute("UPDATE tokens SET revoked=? WHERE grant_id=?", (now, row["grant_id"]))
                log.warning("authorization code reuse, grant %s revoked", row["grant_id"])
                raise OAuthError("invalid_grant", "authorization code already used")
            db.execute("UPDATE codes SET used=? WHERE code_hash=?", (now, row["code_hash"]))
            if row["expires"] < now:
                raise OAuthError("invalid_grant", "authorization code expired")
            ru = form.get("redirect_uri")
            if ru is not None and ru != row["redirect_uri"]:
                raise OAuthError("invalid_grant", "redirect_uri mismatch")
            if not verifier or not (43 <= len(verifier) <= 128) or \
                    not hmac.compare_digest(_b64(hashlib.sha256(verifier.encode()).digest()), row["challenge"]):
                raise OAuthError("invalid_grant", "PKCE verification failed")
            res = form.get("resource")
            if res and not self._ok_resource(res):
                raise OAuthError("invalid_target", "unknown resource")
            g = db.execute("SELECT * FROM grants WHERE grant_id=?", (row["grant_id"],)).fetchone()
            if not g or g["revoked"] or not self.static.has_label(g["label"]):
                raise OAuthError("invalid_grant", "grant revoked")
            return self._issue(db, g["grant_id"], client["client_id"], g["label"], row["scopes"], row["resource"])
        out = _tx_keep_on_error(self.db, f)
        log.info("token issued (code) client=%s", client["client_id"])
        return out

    def _refresh_grant(self, client, form) -> dict:
        rt = str(form.get("refresh_token", ""))
        now = int(time.time())
        persistent = self._persistent(client)

        def f(db):
            row = db.execute("SELECT * FROM tokens WHERE token_hash=? AND kind='refresh'", (_h(rt),)).fetchone()
            if not row or row["client_id"] != client["client_id"]:
                raise OAuthError("invalid_grant", "invalid refresh token")
            g = db.execute("SELECT * FROM grants WHERE grant_id=?", (row["grant_id"],)).fetchone()
            if row["revoked"]:
                if g and not g["revoked"] and row["revoked"] and not persistent:
                    # replay of a rotated refresh token -> revoke the whole grant
                    db.execute("UPDATE grants SET revoked=? WHERE grant_id=?", (now, g["grant_id"]))
                    db.execute("UPDATE tokens SET revoked=? WHERE grant_id=? AND revoked IS NULL", (now, g["grant_id"]))
                    log.warning("refresh token reuse detected, grant %s revoked", g["grant_id"])
                raise OAuthError("invalid_grant", "refresh token revoked")
            if row["expires"] < now:
                raise OAuthError("invalid_grant", "refresh token expired")
            if not g or g["revoked"] or not self.static.has_label(g["label"]):
                raise OAuthError("invalid_grant", "grant revoked")
            scopes = row["scopes"]
            if form.get("scope"):
                want = [s for s in str(form["scope"]).split() if s in SCOPES]
                if not set(want) <= set(scopes.split()):
                    raise OAuthError("invalid_scope", "cannot widen scope")
                scopes = " ".join(want) or scopes
            if persistent:
                db.execute("UPDATE tokens SET expires=? WHERE token_hash=?", (now + self.REFRESH_TTL, row["token_hash"]))
                return self._issue(db, g["grant_id"], client["client_id"], g["label"], scopes, row["resource"], refresh=rt)
            db.execute("UPDATE tokens SET revoked=? WHERE token_hash=?", (now, row["token_hash"]))
            return self._issue(db, g["grant_id"], client["client_id"], g["label"], scopes, row["resource"])
        out = _tx_keep_on_error(self.db, f)
        log.info("token refreshed client=%s rotate=%s", client["client_id"], not persistent)
        return out

    # ---- RFC 7009
    async def revoke(self, request: Request) -> Response:
        form = await request.form()
        client = await self._client_auth(request, form)
        tok = str(form.get("token", ""))
        now = int(time.time())

        def f(db):
            row = db.execute("SELECT * FROM tokens WHERE token_hash=?", (_h(tok),)).fetchone()
            if not row or row["client_id"] != client["client_id"]:
                return
            if row["kind"] == "refresh":
                db.execute("UPDATE grants SET revoked=? WHERE grant_id=?", (now, row["grant_id"]))
                db.execute("UPDATE tokens SET revoked=? WHERE grant_id=? AND revoked IS NULL", (now, row["grant_id"]))
                log.info("revoked grant %s via refresh token (client=%s)", row["grant_id"], client["client_id"])
            else:
                db.execute("UPDATE tokens SET revoked=? WHERE token_hash=?", (now, row["token_hash"]))
                log.info("revoked access token (client=%s)", client["client_id"])
        _tx_keep_on_error(self.db, f)
        return self._nostore(Response(status_code=200))


def _tx_keep_on_error(store: Store, fn):
    """Run fn in a transaction but COMMIT even when it raises OAuthError (replay revocations must persist)."""
    with store.lock:
        store.db.execute("BEGIN IMMEDIATE")
        try:
            out = fn(store.db)
        except OAuthError:
            store.db.execute("COMMIT")
            raise
        except BaseException:
            store.db.execute("ROLLBACK")
            raise
        store.db.execute("COMMIT")
        return out


class _PageErr(Exception):
    pass


class _RedirErr(Exception):
    def __init__(self, uri, error, desc):
        super().__init__(desc)
        self.uri, self.error, self.desc = uri, error, desc


class OAuthRouter:
    """ASGI: serve OAuth/well-known paths, pass everything else to the MCP app."""

    def __init__(self, app, server: OAuthServer):
        self.app, self.server = app, server

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") in OAUTH_PATHS:
            resp = await self.server.handle(Request(scope, receive))
            return await resp(scope, receive, send)
        await self.app(scope, receive, send)
