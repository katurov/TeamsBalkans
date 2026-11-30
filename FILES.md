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
| `server.py` | Entry point: FastMCP app (7 tools, resource, 3 prompts), `/health` and `/` routes, prefix middleware, ASGI composition (Prefix → Trace → Auth → OAuth router → MCP), uvicorn runner (access log without query values) | Run: `python -m pb_mcp.server`. Env: core env, `MCP_HOST`, `MCP_PORT`, `PB_PUBLIC_HOSTS`, `PB_FORWARDED_PREFIX`, `PB_PUBLIC_BASE_URL` |
| `config.py` | `Settings` dataclass read from the environment (the only place that reads secrets) | All variables of `.env.example` |
| `auth.py` | Static Bearer tokens: `TokenStore` (SHA-256 hashes, hot reload), per-label `RateLimiter`, `AuthMiddleware` (401/403/429, scope check for `ask`, accepts OAuth access tokens) | Env: `PB_TOKENS_FILE`, `PB_RATE_LIMIT_PER_MIN`, `PB_ASK_RATE_LIMIT_PER_MIN` |
| `oauth.py` | Embedded OAuth 2.1 authorization server: metadata, DCR, Google-issued Gemini client IDs (user-bound redirect only), consent page (static token), PKCE, token/refresh/rotation, revocation, SQLite store, redirect allowlist, brute-force guard | Env: `PB_PUBLIC_BASE_URL`, `PB_OAUTH_*`. Output: `oauth.sqlite`, `form_secret.key` in the DB dir |
| `oauth_trace.py` | Optional (off by default) request/response trace of the OAuth flow and of 401/403 on `/mcp` (one JSON line per request, secrets masked) | Env: `PB_OAUTH_TRACE=1`. Output: log lines `TRACE {...}` from logger `pb_mcp.oauth.trace` |
| `landing.py` | HTML landing page for `/` (what this is, endpoint, how to connect) | |
| `service.py` | Tool logic: search, profile, events, connections, talk, ask (answer-language detection and prompt), SPARQL, health; `ToolFailure` errors with hints | |
| `backends.py` | Async clients for Fuseki (read-only `/query`) and Weaviate GraphQL; `BackendError` | Core env |
| `catalog.py` | In-memory entity catalog built from the graph (kinds, labels, private literals to hide), refreshed every `PB_CATALOG_TTL` s | |
| `index_schema.py` | Definitions of the Weaviate classes `PB_Entity`, `PB_EventText`, `PB_DocumentBlock`, `PB_CanonicalQuote` and their modules | Env: `PB_GATEWAY_URL`, `PB_EMBED_MODEL`, `PB_RERANK_MODEL`, `PB_LLM_MODEL` |
| `models.py` | Pydantic output models (structured output / `outputSchema`) | |
| `ns.py` | RDF namespaces and prefixes, id normalisation (slug / CURIE / IRI / UUID), deterministic UUIDs | |
| `redact.py` | Masks emails, phones, IBANs, personal ids, invite links, quoted mail tails in all output | Env: `PB_EMAIL_ALLOWLIST` |
| `sparql_guard.py` | Parses SPARQL (rdflib), allows read-only forms only (no SERVICE/FROM/LOAD, also inside subqueries), adds prefixes and LIMIT | Env: `PB_SPARQL_MAX_ROWS`, `PB_SPARQL_TIMEOUT` |
| `public_graph.py` | Public view for `query_sparql`: builds a copy of the graph without private triples and runs user SPARQL on it in an Oxigraph worker process (timeout kill, memory cap) | Env: `PB_SPARQL_TIMEOUT`, `PB_SPARQL_WORKER_MEM` |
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
| `test_sparql_privacy.py` | Public view: bypass attempts (variable predicates, regex FILTER, property paths, DESCRIBE/CONSTRUCT, GRAPH, subqueries, VALUES, computed IRIs, SERVICE) see no private data; timeout kill and recovery (synthetic data) | offline |
| `test_language.py` | English self-documentation (instructions, tools, prompts, resource, errors); question-language detection (ru/en/sr) and the `ask` prompt language rule | offline |
| `test_schema.py` | Weaviate class definitions | offline |
| `test_auth.py` | Bearer auth, rate limits, hot reload (dummy app + real middleware) | offline |
| `test_oauth.py` | Full OAuth flow: metadata, DCR, redirect policy, PKCE, code → token, refresh rotation and reuse, revoke, static-token revocation, scopes, CSRF, brute force, real client IP, Gemini persistent refresh, Google-issued Gemini client ID (accepted only with a user-bound Google redirect), landing page | offline |
| `test_oauth_trace.py` | Trace covers every OAuth step (DCR, consent, token, refresh, reuse, revoke, 401 on `/mcp`) and no secret, code, token, state, csrf or cookie value reaches the log | offline |
| `test_integration.py` | Tools against live Fuseki/Weaviate, PII never leaks, HTTP endpoint requires a token | live (`.env`, `PB_TEST_TOKEN`) |
| `test_golden.py` + `golden.yaml` | 24 golden questions (2 use the LLM) | live |

### Deployment and build

| File | Purpose |
|---|---|
| `mcp/Dockerfile` | Image `python:3.12-slim`, installs `requirements-dev.txt`, non-root user, healthcheck on `/health`, runs `python -m pb_mcp.server` |
| `mcp/deploy/docker-compose.yml` | Service `pb-mcp`: host network, read-only FS, `.env`, mounts `./auth` (ro) and `./oauth` (rw), memory limit, log rotation; image tag from `PB_TAG` |
| `mcp/deploy/nginx-teamsbalkans.teamof.top.conf` | nginx server block: ACME webroot + HTTP→HTTPS on :80, TLS proxy to `127.0.0.1:7353` with streaming settings on :443 |
| `mcp/.env.example` | Template of every environment variable, without values |
| `mcp/requirements.txt` / `requirements-dev.txt` | Runtime dependencies (`mcp[cli]==1.30.0`, httpx, rdflib, pydantic, uvicorn, starlette, PyYAML, pyoxigraph) / + test dependencies |
| `mcp/pytest.ini` | asyncio mode, test path, markers (`live`, `llm`) |
| `mcp/.gitignore`, `mcp/.dockerignore` | Keep secrets and caches out of git and the image |
| `mcp/README.md` | Short pointer to this documentation and a quick start |

## `ingest/` — graph maintenance and loading

Environment for these files: [`ingest/.env.example`](ingest/.env.example) (`FUSEKI_DATASET_URL`, `FUSEKI_QUERY_URL`,
`FUSEKI_ADMIN_URL`, `FUSEKI_USER`, `FUSEKI_PASS`, `WEAVIATE_URL`, `WEAVIATE_API_KEY`, `OLLAMA_*`, `GRAPH_NT`,
`PB_PROJECT_DIR`, `PB_DUMP_DIR`, `GITEX_OUT_DIR`, `PB_MCP_URL`, `PB_MCP_TOKEN`). Install script dependencies with
`pip install -r ingest/scripts/requirements.txt`.

| File | Purpose | Run | Input → output |
|---|---|---|---|
| `ingest/UPDATE_PROCEDURE.md` | **The procedure** for loading and updating nodes in the production graph: backup, INSERT/UPDATE/DELETE templates, IRI scheme, duplicates, triple-count reconciliation, Weaviate rebuild, MCP smoke test, rollback, personal-data rules | read | |
| `ingest/NOTES.md` | Handoff notes: graph-edit workflow in short, graph conventions, one line per file, what was deliberately excluded and why | read | |
| `ingest/.env.example` | Variable names for the ingest scripts (no values) | `cp .env.example .env` | |
| `ingest/.gitignore` | Ignores caches and a local `.env` | | |
| `ingest/scripts/requirements.txt` | Dependencies of the scripts (`requests`, `pyoxigraph`, `rdflib`) | `pip install -r …` | |
| `ingest/scripts/graph_store.py` | Shared loader of a local N-Triples dump; imported by `checks.py` and `dups.py` | not run directly | `.nt` → in-memory store |
| `ingest/scripts/checks.py` | Integrity checks on a dump: dangling IRIs, names, dates, quotes. Never writes to Fuseki | `python3 scripts/checks.py --nt graph.nt [--out checks_out.json]` (or `GRAPH_NT=…`) | `.nt` → report (stdout / JSON) |
| `ingest/scripts/dups.py` | Finds likely duplicate people/organisations/places/events by name, alias and slug (skips pairs already linked by `owl:sameAs` / `owl:differentFrom`) | `python3 scripts/dups.py --nt graph.nt` | `.nt` → candidate groups (stdout) |
| `ingest/scripts/rebuild_vectors_legacy_ollama.py` | ⚠️ **Legacy, not for production.** Rebuild of `PB_*` classes in a *local* Weaviate with Ollama `bge-m3` embeddings (`vectorizer: none`). Dry-run by default. Renamed from `rebuild_vectors.py`; the production index is rebuilt by `mcp/scripts/rebuild_vectors.py` | `python3 scripts/rebuild_vectors_legacy_ollama.py [--dry-run] [--apply --model bge-m3:latest]` | Fuseki → local Weaviate; env `FUSEKI_DATASET_URL`/`FUSEKI_QUERY_URL`, `FUSEKI_USER`, `FUSEKI_PASS`, `FUSEKI_ADMIN_URL`, `WEAVIATE_URL`, `WEAVIATE_API_KEY`, `OLLAMA_EMBED_URL`, `OLLAMA_MODEL`, `OLLAMA_EMBED_DIM`, `PB_PROJECT_DIR`, `PB_DUMP_DIR` |
| `ingest/examples/gitex/generate_gitex_patch.py` | Sample generator of a SPARQL patch (GITEX AI Belgrade) with expected-count reconciliation. Does not touch Fuseki | `GRAPH_NT=graph.nt python3 examples/gitex/generate_gitex_patch.py` | `.nt` → overwrites `gitex_patch.rq`, `gitex_expected_counts.txt`, `README.md` in its dir (or `GITEX_OUT_DIR`) |
| `ingest/examples/gitex/gitex_patch.rq` | The generated patch (DELETE 9, INSERT 559), **already applied** to production; for studying the form only | | |
| `ingest/examples/gitex/gitex_expected_counts.txt` | Triple-count reconciliation for that patch | | |
| `ingest/examples/gitex/README.md` | What the GITEX patch does and the order it was applied in | read | |
| `ingest/docs/RDFREADME.md` | General architecture of the ontological system (knowledge core, fact assertions, quotes, evidence pipeline); examples use sample archival data | read | |
| `ingest/docs/REFERENTIAL_INTEGRITY_RULES.md` | Graph ↔ Weaviate referential-integrity rules (`uuid5(NAMESPACE_URL, IRI)`, back-links) | read | |
| `ingest/docs/ENTITY_REMEDIATION_METHOD.md` | Method for finding and merging missing or duplicate entities | read | |
| `ingest/docs/PROJECT_INFRA.md` | Infrastructure, prefixes and `PB_*` class layout | read | |
| `ingest/docs/mcp_fix_spec.md` | Historical specification for the MCP server (PII filtering, id handling, `PB_*` classes), implemented by `mcp/` | read | |
| `ingest/schemas/weaviate-pb-ollama.json` | `PB_*` schema snapshot of the legacy local index (`vectorizer: none`). Production schema is defined in `mcp/pb_mcp/index_schema.py` | | |
| `ingest/skills/people-balkans-analyst/SKILL.md` | Agent skill: how to answer questions with the PeopleBalkans MCP tools and how to format answers | load into an agent | |
