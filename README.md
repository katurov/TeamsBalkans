# TeamsBalkans — PeopleBalkans MCP

PeopleBalkans is a knowledge graph about the Balkan tech community (Serbia and neighbours): people,
organisations, events, talks, venues and products. This repository holds the **MCP server** that exposes the
graph to AI assistants (Claude, ChatGPT, Gemini, Claude Code, Cursor, …) and, separately, the **ingest** tooling
that loads the graph and the search index.

| Directory | What | Owner |
|---|---|---|
| [`mcp/`](mcp/) | MCP server v2 (Python, official `mcp` SDK), tests, deployment files | MCP server |
| [`ingest/`](ingest/) | Graph editing and loading procedure (Fuseki), QA scripts, legacy local indexing, data-model docs, analyst skill | Ingest / graph maintenance |

Every file and script is described in [FILES.md](FILES.md).

Public endpoint: **`https://teamsbalkans.teamof.top/mcp`** (Streamable HTTP). Access is by invitation only: the owner
hands out personal tokens. Landing page with connection instructions: https://teamsbalkans.teamof.top/

## Current status / known issues

> State of the production server (MCP v2.2.0) as of 2026-11-30.

- **Trace logging is OFF** (`PB_OAUTH_TRACE=0`). The [OAuth trace](#oauth-trace) module is still available for
  debugging a client connection; secrets are masked when it is on.
- **Answer language.** All self-documentation the server sends to clients (instructions, tool and parameter
  descriptions, result fields, prompts, errors) is in English. The server instructions tell the model to reply in the
  language of the user's question. Graph data is returned as stored (Russian, Serbian or English, not translated);
  `ask` generates its answer in the language of the question, or in its optional `lang` (ISO 639-1) argument.
- **Gemini: remove legacy Gems/skills.** Old Gems, saved instructions or skills that reference the legacy gateway tool
  names (`get_dossier`, `get_speech_text`, `get_resource_rdf`) make Gemini look for tools that no longer exist and
  ignore the current ones (`search`, `get_profile`, `find_events`, `connections`, `get_talk`, `ask`,
  `query_sparql`). Delete them, then start a new chat.

## Architecture

```
 MCP clients ──HTTPS──▶ nginx (TLS, Let's Encrypt) ──▶ MCP server 127.0.0.1:7353 (Docker)
 (Claude, ChatGPT,                                      │  auth: static Bearer tokens + embedded OAuth 2.1 AS
  Gemini, Cursor…)                                      ├──▶ Apache Jena Fuseki — dataset PeopleBalkans (source of truth,
                                                        │      read-only SPARQL)
                                                        └──▶ Weaviate — classes PB_Entity, PB_EventText,
                                                               PB_DocumentBlock, PB_CanonicalQuote (hybrid BM25+vector,
                                                               reranker, generative module for `ask`)
```

- **Graph (Fuseki)** is the source of truth. The MCP server only queries it (read-only `/query` endpoint).
  An in-memory catalog of entities is built from the graph at startup and refreshed every `PB_CATALOG_TTL` seconds.
- **Search index (Weaviate)** holds derived `PB_*` classes with deterministic UUIDs (`uuid5(NAMESPACE_URL, IRI)`),
  rebuilt from the graph by `mcp/scripts/rebuild_vectors.py`. Embeddings (`text2vec-openai`,
  `openai/text-embedding-3-small`), reranking (`reranker-cohere`, `cohere/rerank-v3.5`) and generation
  (`generative-openai`, `openai/gpt-4o`) run inside Weaviate modules through a local OpenAI-compatible model gateway,
  so the MCP server itself holds no model API key.
- **MCP server** — FastMCP, Streamable HTTP (stateless), structured output (pydantic models / `outputSchema`).
  Contacts (emails, phone numbers, IBANs, personal IDs…) are masked in every response; SPARQL is parsed and
  restricted to read-only queries with a row limit and a timeout, and runs against a *public view* of the graph
  (see [SPARQL privacy](#sparql-privacy)).
- **Auth** — every MCP request needs `Authorization: Bearer <token>`:
  - *static tokens* (labels `pb-01`, `pb-02`, …): only SHA-256 hashes are stored, constant-time comparison,
    hot reload of the hash file;
  - *OAuth 2.1* (for web connectors): embedded authorization server — RFC 8414 / OIDC discovery, RFC 9728
    protected-resource metadata, open Dynamic Client Registration (RFC 7591) limited to an allowlist of redirect URIs,
    platform-issued Gemini client IDs (see below), PKCE S256 only, RFC 9207 `iss`, RFC 8707 `resource`, RFC 7009 revocation. There are no user accounts: on the
    consent page the person pastes their static token; the grant is bound to that token's label, so revoking the
    token also kills all its OAuth grants. Access token 1 h, refresh token 30 days with rotation and reuse detection
    (Google redirect hosts get a non-rotating "persistent" refresh token, as Google requires).
  - Scopes: `pb.read` (all tools except `ask`) and `pb.ask` (LLM answers). Static tokens have both.
  - Rate limit per token label: 60 requests/min, of which 10/min for `ask`. Brute-force and CSRF protection on the
    consent form.

## MCP tools, resources and prompts

All tools are read-only (`readOnlyHint`).

| Tool | Purpose |
|---|---|
| `search` | Hybrid search (BM25 + vectors + reranker) over entities, events, talks, document blocks and quotes; filters by type and city, adjustable BM25/vector balance, pagination |
| `get_profile` | Entity dossier: types, roles, affiliations, events, talks, sources (accepts slug, `pbe:` CURIE, IRI or UUID) |
| `find_events` | Events (optionally individual talks) by topic, city, organiser and dates; sorting and pagination |
| `connections` | Shortest paths (up to 5 hops) between two entities: who is connected to whom and through what |
| `get_talk` | A talk or event in detail: speakers, venue, description and paged text/transcript blocks |
| `ask` | Short answer in the question's language (or `lang`), generated from retrieved sources, with cited ids (needs `pb.ask`) |
| `query_sparql` | Read-only SPARQL (`SELECT`/`ASK`/`CONSTRUCT`/`DESCRIBE`) over the public view of the graph, standard prefixes added automatically, row limit and timeout |

Resource `pb://entity/{slug}` (Markdown dossier). Prompts: `meeting_dossier`, `events_digest`, `who_works_on`.
Open HTTP routes: `/health`, `/` (landing page), OAuth endpoints (`/.well-known/*`, `/register`, `/authorize`,
`/token`, `/revoke`).

## Connecting a client

Ask the owner for a personal token first. Endpoint: `https://teamsbalkans.teamof.top/mcp`.

- **Claude (claude.ai, Desktop, mobile)** — [help](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp):
  *Customize → Connectors → "+ Add" → "Add custom connector"*, enter a name and the URL, *Continue*; under
  *OAuth client* choose *"Register automatically"*, then *Add → Connect*. On the server's page paste your token and
  click «Разрешить» (Allow). Free plan: one custom connector; Team/Enterprise: an Owner adds it first.
  Without OAuth: *Request headers* → `Authorization: Bearer <token>`.
- **ChatGPT (web)** — [help](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt),
  [guide](https://developers.openai.com/api/docs/guides/custom-mcp-server): *Plugins → "+" → Add custom MCP server*,
  Server URL, Authentication *OAuth*, *"I understand and want to continue" → Create as a plugin*, install, use with
  `@`. Web only; full MCP on Business and Enterprise/Edu (on Business an admin/owner creates it), Pro can connect
  servers with read/fetch permissions (all tools here are read-only).
- **Gemini (gemini.google.com)** — [help](https://support.google.com/gemini/answer/17209137):
  *Settings → Connected Apps* (or *Personal Intelligence → Connected Apps*) → *Custom apps → "Add a custom app"*,
  enter the URL, *Next*, follow the OAuth page. Google's requirements: 18+, in the US, personal Google account,
  History on, English only. Leave *Advanced features* empty. Gemini may skip `/register` and start the flow with a
  client ID issued by Google; the server accepts it only together with a Google user-bound redirect URI
  (`https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-…`) and stores it as a public client bound
  to that single redirect URI after the token is accepted on the consent page. If the consent page shows a different
  server's error (for example `{"detail": "Entity not found: …/authorize"}`), the browser resolves the domain to
  another host (local DNS override on the home router): check `nslookup teamsbalkans.teamof.top`.
  Never paste the access token into *Client ID* or *Client secret*: the server refuses such a request and the token
  has to be replaced (`manage_tokens.py revoke` + `add`). As a fallback, ask the owner for a
  Client ID/Secret and enter them under *Advanced features → Show more* (see "OAuth administration").
- **Claude Code**:
  `claude mcp add --transport http peoplebalkans https://teamsbalkans.teamof.top/mcp --header "Authorization: Bearer <token>"`
- **Cursor** (`~/.cursor/mcp.json`):
  `{"mcpServers":{"peoplebalkans":{"url":"https://teamsbalkans.teamof.top/mcp","headers":{"Authorization":"Bearer ${env:PB_TOKEN}"}}}}`
- **Python**: `streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"})`, or
  `OAuthClientProvider` (see `mcp/scripts/oauth_e2e.py`).

## Deployment

Requirements: Docker with compose, a reachable Fuseki dataset with the graph, Weaviate with the `PB_*` classes and
the model gateway, nginx for TLS.

Layout of the deploy directory (example `/opt/peoplebalkans`, nothing of this except `app/` comes from git):

```
<deploy dir>/
  .env                 # secrets and settings (chmod 600), template: mcp/.env.example
  docker-compose.yml   # copy of mcp/deploy/docker-compose.yml
  app/                 # contents of mcp/ (build context)
  auth/tokens.json     # SHA-256 hashes of static tokens (mounted read-only)
  TOKENS.txt           # plain tokens (chmod 600, never mounted, never committed)
  oauth/               # OAuth SQLite store + form HMAC key (chmod 700)
```

```bash
cd <deploy dir>
mkdir -p auth oauth && chmod 700 oauth
cp app/deploy/docker-compose.yml docker-compose.yml
python3 app/scripts/manage_tokens.py generate --count 10 --prefix pb
docker compose build && docker compose up -d
docker tag peoplebalkans-mcp:latest peoplebalkans-mcp:$(git -C app rev-parse --short HEAD)   # for rollback
curl -s http://127.0.0.1:7353/health
```

The container runs read-only, with `network_mode: host`, bound to `127.0.0.1:7353`, as the host service user
(`PB_UID`/`PB_GID`). nginx: `mcp/deploy/nginx-teamsbalkans.teamof.top.conf` (HTTP→HTTPS, ACME http-01 webroot,
proxy with streaming settings). Certificate:
`certbot certonly --webroot -w /var/www/certbot -d <domain> --deploy-hook "systemctl reload nginx"`.
All public URLs are derived from `PB_PUBLIC_BASE_URL`; setting it empty disables OAuth (Bearer keeps working).

## Token management

```bash
cd <deploy dir>
python3 app/scripts/manage_tokens.py list            # labels and dates, never tokens
python3 app/scripts/manage_tokens.py add pb-11       # new token appended to TOKENS.txt
python3 app/scripts/manage_tokens.py revoke pb-03    # removes the hash and the TOKENS.txt line, revokes its OAuth grants
```

The server re-reads `auth/tokens.json` within ~2 s; no restart needed. Logs contain token labels only.

### OAuth administration

```bash
A="docker compose run --rm -T pb-mcp python scripts/oauth_admin.py"
$A list-clients ; $A list-grants [--label pb-03] [--all]
$A revoke-grant <grant_id> ; $A revoke-label pb-03 ; $A delete-client <client_id> ; $A cleanup --days 7
# manual Client ID/Secret (e.g. Gemini without DCR); the secret is written to oauth/manual_clients/<id>.txt (0600), never printed
$A add-client --name Gemini --redirect-uri 'https://oauth-redirect.googleusercontent.com/r/*'
```

#### OAuth trace

Off by default (and off in production since v2.2.0). Set `PB_OAUTH_TRACE=1` in `.env` and run `docker compose up -d` to log one JSON line (logger `pb_mcp.oauth.trace`,
prefix `TRACE`) for every request to `/.well-known/*`, `/register`, `/authorize`, `/token`, `/revoke` and for every
401/403 answer on `/mcp`: method, path, client IP, User-Agent, headers, query, body, status, response headers and
body, redirect `Location`. `Authorization`, `Cookie` and `Set-Cookie` are logged only as present; `client_secret`,
`code`, `code_verifier`, `refresh_token`, `access_token`, the consent-form token, `csrf` and `req` become
`<len=N sha256:abcd>`; `state` becomes `<len=N>`; `client_id` values other than this server's `pbc_…` IDs or https
URLs, and any value equal to a live access token, are masked the same way; HTML pages are reduced to their headings
and visible messages. Independently of the trace, the uvicorn access log keeps only the names of query parameters
(`/authorize?[response_type,client_id,…]`), never their values.

```bash
docker compose logs --since 1h pb-mcp | grep ' TRACE ' | cut -d' ' -f6- | jq -c '{path,method,status,ip,ua}'
```

Gemini clients created automatically from a Google-issued client ID are listed with source `auto`; remove one with
`delete-client <client_id>`. Unused `auto` clients are cleaned up like DCR clients. Set `PB_OAUTH_AUTO_CLIENT_HOSTS=`
(empty) to switch this off and require DCR or a manual client.

Allowed redirect URIs (default `PB_OAUTH_REDIRECT_ALLOWLIST`), taken from the vendors' documentation:
Google `https://oauth-redirect{,-sandbox,-test}.googleusercontent.com/{r,a}/*`; Claude
`https://claude.ai/api/mcp/auth_callback`; ChatGPT `https://chatgpt.com/connector_platform_oauth_redirect` and
`https://chatgpt.com/connector/oauth/*`; loopback `http://localhost:*/callback`, `http://127.0.0.1:*/callback`.

## Tests

```bash
cd mcp
python -m pytest -q -m "not live"          # offline: redaction, SPARQL guard, schema, auth, full OAuth flow
python -m pytest -q                        # + live tests against Fuseki/Weaviate (needs .env; PB_TEST_TOKEN for the HTTP check)
python scripts/run_golden.py [--no-llm]    # golden questions (tests/golden.yaml)
PB_TOKEN=<token> python scripts/mcp_smoke.py https://teamsbalkans.teamof.top/mcp      # e2e with the real MCP client
PB_TOKEN=<token> python scripts/oauth_e2e.py --url https://teamsbalkans.teamof.top/mcp # e2e OAuth (DCR → consent → refresh → revoke)
```

On the server, run them inside the container: `docker compose run --rm -T pb-mcp python -m pytest -q`.
State at v2.2.0: see the release notes in the commit message (all tests and golden questions pass).

## SPARQL privacy

`query_sparql` never runs user queries on Fuseki. At startup and after each catalog refresh the server dumps the
graph once, removes every private triple, and loads the rest into an in-memory Oxigraph store that lives in a separate
worker process (memory cap `PB_SPARQL_WORKER_MEM`, killed and restarted when a query exceeds `PB_SPARQL_TIMEOUT`).
Removed before loading: triples whose subject or object is a private resource (`schema:EmailMessage`, or
`pb:accessPolicy` other than `pb:Public`), triples with a contact/correspondence predicate (`schema:articleBody`,
`sender`, `recipient`, `email`, `telephone`, `faxNumber`, `pb:email`, `pb:phone`), literals known to be private, and
blank nodes reachable only from private resources. A private value therefore cannot be selected, matched in a
`FILTER`/regex, reached through a variable predicate, a property path, a subquery, `VALUES`, `DESCRIBE`/`CONSTRUCT`
or `GRAPH` — it is not in the data. `SERVICE`, `FROM`, `LOAD` and updates are rejected by the guard; output is still
redacted afterwards as defence in depth. `/health` reports the view size (`sparql_public_view`).

## Rebuilding the search index

`python mcp/scripts/rebuild_vectors.py` drops and recreates only the `PB_*` classes and reindexes them from Fuseki
(about 25 minutes; `--dry-run`, `--only PB_EventText`, `--dump file.jsonl`). Loading the graph itself and updating
nodes are described in "Updating the graph".

## Updating the graph

The Fuseki graph is the only source of truth; the Weaviate index is always rebuilt from it. The full step-by-step
procedure for loading, adding, updating, merging and deleting nodes is in
**[ingest/UPDATE_PROCEDURE.md](ingest/UPDATE_PROCEDURE.md)**. In short:

1. **Backup**: `GET $FUSEKI_DATASET_URL/data` (`Accept: application/n-triples`), keep the file, note `wc -l`.
2. **Edit**: `POST` a SPARQL Update (`.rq`) to `$FUSEKI_DATASET_URL/update` — expect HTTP 204. Follow the IRI scheme
   and conventions (`uuid5(NAMESPACE_URL, IRI)` identifiers, document chunks via `pb:hasVectorBlock`, no emails,
   phones or private data in the graph). A worked example is `ingest/examples/gitex/`.
3. **Verify**: dump again and compare the triple count with the expected `previous − DELETE + INSERT`; run
   `ingest/scripts/checks.py` and `ingest/scripts/dups.py` on the dump.
4. **Reindex**: `docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py` (production script from `mcp/`,
   ~25 min, `--only`/`--dry-run`/`--dump` available). Do **not** use `ingest/scripts/rebuild_vectors_legacy_ollama.py`
   in production — it targets the old local Ollama index.
5. **Smoke test** the MCP (`mcp/scripts/mcp_smoke.py`, `search`, `get_profile`).
6. **Rollback** if needed: `PUT` the backup to `$FUSEKI_DATASET_URL/data`, then reindex.

Nothing is written to the live graph without the owner's consent and a fresh backup. Background documents on the data
model and integrity rules are in `ingest/docs/`; `ingest/NOTES.md` lists what was deliberately left out (data dumps,
mail, one-off patches).

## Rollback

- Every deploy is tagged `peoplebalkans-mcp:<git sha>`: `PB_TAG=<sha> docker compose up -d --no-build`.
- Disable OAuth only: empty `PB_PUBLIC_BASE_URL`, `docker compose up -d`.
- Stop the MCP entirely: `docker compose down` (nothing else is affected).
- Index: drop the `PB_*` classes (only those) or rebuild them with the script.

## Known limitations

- Read-only by design: the MCP never writes to the graph or the index.
- `ask` costs model tokens and is limited to 10 requests/min per token; answers are only as good as retrieval.
- User-facing strings (tool titles, error hints, consent and landing pages) are in Russian.
- Gemini custom apps are limited by Google to adults in the US with personal accounts and English UI;
  ChatGPT custom MCP needs Business/Enterprise/Edu (Pro: read/fetch only).
- The graph is a snapshot; freshness depends on the ingest procedure. Contacts are masked, but source texts
  may still mention people by name.
- Pinned to `mcp==1.30.0` (FastMCP API); SDK 2.x renamed it and is not supported yet.
