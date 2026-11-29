# FILES

What every file in this repository is for, how to run it, its inputs/outputs and the environment it needs.
Environment variables are documented in [`mcp/.env.example`](mcp/.env.example); "core env" below means
`FUSEKI_URL, FUSEKI_DATASET, FUSEKI_USER, FUSEKI_PASS, WEAVIATE_URL, WEAVIATE_API_KEY` (+ optional `PB_*` model settings).

## Root

| File | Purpose |
|---|---|
| `README.md` | Project overview, architecture, tools, deployment, tokens, tests, rollback, client setup |
| `FILES.md` | This file |
| `.gitignore` | Keeps secrets, runtime state (tokens, OAuth DB, keys) and data dumps out of git |

## `mcp/` — MCP server

### Server package `mcp/pb_mcp/`

| File | Purpose | Notes |
|---|---|---|
| `__init__.py` | Package version (`__version__`, reported in `serverInfo` and `/health`) | |
| `server.py` | Entry point: FastMCP app (7 tools, resource, 3 prompts), `/health` and `/` routes, prefix middleware, ASGI composition (Prefix → Auth → OAuth router → MCP), uvicorn runner | Run: `python -m pb_mcp.server`. Env: core env, `MCP_HOST`, `MCP_PORT`, `PB_PUBLIC_HOSTS`, `PB_FORWARDED_PREFIX`, `PB_PUBLIC_BASE_URL` |
| `config.py` | `Settings` dataclass read from the environment (the only place that reads secrets) | All variables of `.env.example` |
| `auth.py` | Static Bearer tokens: `TokenStore` (SHA-256 hashes, hot reload), per-label `RateLimiter`, `AuthMiddleware` (401/403/429, scope check for `ask`, accepts OAuth access tokens) | Env: `PB_TOKENS_FILE`, `PB_RATE_LIMIT_PER_MIN`, `PB_ASK_RATE_LIMIT_PER_MIN` |
| `oauth.py` | Embedded OAuth 2.1 authorization server: metadata, DCR, consent page (static token), PKCE, token/refresh/rotation, revocation, SQLite store, redirect allowlist, brute-force guard | Env: `PB_PUBLIC_BASE_URL`, `PB_OAUTH_*`. Output: `oauth.sqlite`, `form_secret.key` in the DB dir |
| `landing.py` | HTML landing page for `/` (what this is, endpoint, how to connect) | |
| `service.py` | Tool logic: search, profile, events, connections, talk, ask, SPARQL, health; `ToolFailure` errors with hints | |
| `backends.py` | Async clients for Fuseki (read-only `/query`) and Weaviate GraphQL; `BackendError` | Core env |
| `catalog.py` | In-memory entity catalog built from the graph (kinds, labels, private literals to hide), refreshed every `PB_CATALOG_TTL` s | |
| `index_schema.py` | Definitions of the Weaviate classes `PB_Entity`, `PB_EventText`, `PB_DocumentBlock`, `PB_CanonicalQuote` and their modules | Env: `PB_GATEWAY_URL`, `PB_EMBED_MODEL`, `PB_RERANK_MODEL`, `PB_LLM_MODEL` |
| `models.py` | Pydantic output models (structured output / `outputSchema`) | |
| `ns.py` | RDF namespaces and prefixes, id normalisation (slug / CURIE / IRI / UUID), deterministic UUIDs | |
| `redact.py` | Masks emails, phones, IBANs, personal ids, invite links, quoted mail tails in all output | Env: `PB_EMAIL_ALLOWLIST` |
| `sparql_guard.py` | Parses SPARQL (rdflib), allows read-only forms only, adds prefixes and LIMIT | Env: `PB_SPARQL_MAX_ROWS`, `PB_SPARQL_TIMEOUT` |
| `text.py` | Text folding / transliteration (Cyrillic ↔ Latin), tokens, city synonyms | |
| `golden.py` | Golden-set runner used by pytest and `scripts/run_golden.py` | Input: `tests/golden.yaml` |

### Scripts `mcp/scripts/`

| Script | Purpose | Run | Input → output | Env |
|---|---|---|---|---|
| `manage_tokens.py` | Create / add / revoke / list static Bearer tokens; revoking also revokes the label's OAuth grants. Stdlib only, never prints tokens | On the host: `python3 app/scripts/manage_tokens.py generate --count 10 --prefix pb` · `add pb-11` · `revoke pb-03` · `list` | → `<PB_BASE>/auth/tokens.json` (hashes), `<PB_BASE>/TOKENS.txt` (plain, 0600); updates `<PB_BASE>/oauth/oauth.sqlite` on revoke | `PB_BASE` (default `/opt/peoplebalkans`) |
| `oauth_admin.py` | List/revoke OAuth clients and grants, create a manual Client ID/Secret, clean up unused DCR clients | In the container: `docker compose run --rm -T pb-mcp python scripts/oauth_admin.py list-clients` (also `list-grants`, `revoke-grant`, `revoke-label`, `delete-client`, `add-client`, `cleanup`) | OAuth SQLite → stdout; `add-client` writes the secret to `<db dir>/manual_clients/<id>.txt` (0600) | `PB_OAUTH_DB`, `PB_OAUTH_REDIRECT_ALLOWLIST` |
| `rebuild_vectors.py` | Drop and rebuild the `PB_*` Weaviate classes from the Fuseki graph (~25 min) | `python scripts/rebuild_vectors.py [--only PB_EventText] [--dry-run] [--dump objs.jsonl]` | Fuseki graph → Weaviate `PB_*` objects (vectors computed by Weaviate) | Core env, `PB_GATEWAY_URL`, model vars |
| `run_golden.py` | Run the golden questions and print a pass/fail table | `python scripts/run_golden.py [--no-llm]` | `tests/golden.yaml` → stdout, exit code | Core env |
| `mcp_smoke.py` | End-to-end check with the real MCP client over HTTP: 401 without/with wrong token, all 7 tools, resource, prompt, error case | `PB_TOKEN=<token> python scripts/mcp_smoke.py https://teamsbalkans.teamof.top/mcp` (or `--token-file`) | → stdout `SMOKE: PASS/FAIL` | `PB_TOKEN` |
| `oauth_e2e.py` | End-to-end OAuth with `OAuthClientProvider`: discovery via 401 → metadata → DCR → consent with a static token → code → token → tool calls → refresh rotation → reuse rejection → revoke; second run with `pb.read` only | `PB_TOKEN=<token> python scripts/oauth_e2e.py --url https://teamsbalkans.teamof.top/mcp [--connect 127.0.0.1:7353]` | → stdout `RESULT PASS/FAIL`; registers test clients (delete them afterwards with `oauth_admin.py delete-client`) | `PB_TOKEN` |

### Tests `mcp/tests/`

| File | What it covers | Needs |
|---|---|---|
| `conftest.py` | Fixtures; skips `live` tests when `FUSEKI_PASS` is not set | |
| `test_redact.py` | PII masking (fake emails/phones in fixtures) | offline |
| `test_sparql_guard.py` | Read-only SPARQL enforcement, injections | offline |
| `test_schema.py` | Weaviate class definitions | offline |
| `test_auth.py` | Bearer auth, rate limits, hot reload (dummy app + real middleware) | offline |
| `test_oauth.py` | Full OAuth flow: metadata, DCR, redirect policy, PKCE, code → token, refresh rotation and reuse, revoke, static-token revocation, scopes, CSRF, brute force, real client IP, Gemini persistent refresh, landing page | offline |
| `test_integration.py` | Tools against live Fuseki/Weaviate, PII never leaks, HTTP endpoint requires a token | live (`.env`, `PB_TEST_TOKEN`) |
| `test_golden.py` + `golden.yaml` | 24 golden questions (2 use the LLM) | live |

### Deployment and build

| File | Purpose |
|---|---|
| `mcp/Dockerfile` | Image `python:3.12-slim`, installs `requirements-dev.txt`, non-root user, healthcheck on `/health`, runs `python -m pb_mcp.server` |
| `mcp/deploy/docker-compose.yml` | Service `pb-mcp`: host network, read-only FS, `.env`, mounts `./auth` (ro) and `./oauth` (rw), memory limit, log rotation; image tag from `PB_TAG` |
| `mcp/deploy/nginx-teamsbalkans.teamof.top.conf` | nginx server block: ACME webroot + HTTP→HTTPS on :80, TLS proxy to `127.0.0.1:7353` with streaming settings on :443 |
| `mcp/.env.example` | Template of every environment variable, without values |
| `mcp/requirements.txt` / `requirements-dev.txt` | Runtime dependencies (`mcp[cli]==1.30.0`, httpx, rdflib, pydantic, uvicorn, starlette, PyYAML) / + test dependencies |
| `mcp/pytest.ini` | asyncio mode, test path, markers (`live`, `llm`) |
| `mcp/.gitignore`, `mcp/.dockerignore` | Keep secrets and caches out of git and the image |
| `mcp/README.md` | Short pointer to this documentation and a quick start |

## `ingest/` — to be added

Graph loading (Fuseki), Weaviate indexing and the node load/update procedure will be added in a separate commit.
