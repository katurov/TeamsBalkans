# PeopleBalkans ingest handoff

Files for the `ingest/` folder of https://github.com/katurov/TeamsBalkans. README.md, FILES.md and the push are done by the PeopleBalkans MCP Dev agent. This tree has no secrets, graph dumps or raw email.

Production graph: Fuseki dataset `PeopleBalkans` at `$FUSEKI_DATASET_URL` (basic auth: `FUSEKI_USER` / `FUSEKI_PASS`). The Weaviate index on the same host is rebuilt from the graph. The step-by-step procedure is in `UPDATE_PROCEDURE.md`.

## Graph edit workflow (short)

1. Backup: `GET $FUSEKI_DATASET_URL/data` (`Accept: application/n-triples`), save the file, `wc -l`.
2. SPARQL Update: `POST` a `.rq` file to `$FUSEKI_DATASET_URL/update` (`Content-Type: application/sparql-update`); expect HTTP 204.
3. Dump again and compare `wc -l` with the expected count (previous − DELETE + INSERT). Compare pyoxigraph dumps by line count, not by exact text (language tags are lowercased).
4. Rebuild Weaviate. On Oracle: `cd /opt/peoplebalkans && docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py` (~25 min; search degrades meanwhile). The local Ollama script in this folder is only for a non-production index and defaults to dry-run (`--apply` writes).
5. Smoke-test MCP (`search`, `get_profile`).
6. Rollback: `PUT` the backup to `$FUSEKI_DATASET_URL/data` and rebuild the index again.

Details, SPARQL templates, the IRI scheme and the `--only` / `--dry-run` / `--dump` options are in `UPDATE_PROCEDURE.md`.

## Graph conventions

- `pb:hasHost` is for people who host or emcee an event, not venues and not host organisations.
- Exhibitors are `schema:attendee`.
- Media partners are `pb:hasCommunityPartner` / `pb:communityPartnerOf`.
- Identifier: `pb:uuid` = `schema:identifier` = `uuid5(NAMESPACE_URL, IRI)`.
- Document chunk: block IRI `urn:uuid:{uuid5(NAMESPACE_URL, "{doc_iri}#chunk_{seq}")}`, link `pb:hasVectorBlock`, text in `schema:text`.
- Do not put emails, phone numbers, private addresses or email bodies into the graph.

## Environment variables

Names and purpose are in `.env.example`. Values and passwords must not be committed.

## Files

`.gitignore` — ignores `__pycache__/`, `*.pyc` and a local `.env`.

`.env.example` — environment-variable template (names only; copy to `.env` and fill in locally).

`UPDATE_PROCEDURE.md` — step-by-step procedure for loading and updating nodes in the production graph on Oracle: backup, INSERT/UPDATE/DELETE, duplicates, Weaviate rebuild, MCP smoke test.

`NOTES.md` — this file: purpose of each artefact and how to run it.

`scripts/requirements.txt` — dependencies of the local scripts (`requests`, `pyoxigraph`, `rdflib`). Install with `pip install -r scripts/requirements.txt`.

`scripts/graph_store.py` — shared loader for a local N-Triples dump used by QA; not run on its own, imported by `checks.py` and `dups.py`.

`scripts/checks.py` — graph integrity checks (dangling IRIs, names, dates, quotes) against a local dump; does not write to Fuseki. Run: `python3 scripts/checks.py --nt graph.nt` or `GRAPH_NT=graph.nt python3 scripts/checks.py --out checks_out.json`.

`scripts/dups.py` — finds likely duplicate people/organisations/places/events by name, alias and slug; skips groups already linked with `owl:sameAs` / `owl:differentFrom`. Run: `python3 scripts/dups.py --nt graph.nt`.

`scripts/rebuild_vectors_legacy_ollama.py` — legacy local rebuild of the `PB_*` Weaviate classes from the graph via Ollama (dry-run by default; write with `--apply --model bge-m3:latest`). Requires `FUSEKI_DATASET_URL` (or `FUSEKI_QUERY_URL`), `WEAVIATE_URL` and `OLLAMA_EMBED_URL`. Do not use this on production Oracle: that host has its own script in the MCP image (see `UPDATE_PROCEDURE.md`).

`examples/gitex/generate_gitex_patch.py` — sample SPARQL-patch generator (does not touch Fuseki). Run: `GRAPH_NT=/path/to/graph.nt python3 examples/gitex/generate_gitex_patch.py` — overwrites `gitex_patch.rq`, the expected-count file and the README in the script directory (or in `GITEX_OUT_DIR`).

`examples/gitex/gitex_patch.rq` — already-applied example patch for GITEX AI Belgrade (DELETE 9, INSERT 559). For studying the form, not for re-applying to production without a check.

`examples/gitex/gitex_expected_counts.txt` — triple-count reconciliation for that patch. How to write such files for new edits is in `UPDATE_PROCEDURE.md`.

`examples/gitex/README.md` — description of the GITEX patch and the historical apply order; hosts replaced with `$FUSEKI_DATASET_URL`. The current production procedure is in `UPDATE_PROCEDURE.md`.

`docs/RDFREADME.md` — description of the PeopleBalkans RDF model and ontology (there was no separate OWL file in the sources).

`docs/REFERENTIAL_INTEGRITY_RULES.md` — graph ↔ Weaviate referential-integrity rules: `uuid5(NAMESPACE_URL, IRI)`, reverse `fuseki_uri` links.

`docs/ENTITY_REMEDIATION_METHOD.md` — method for finding and merging missing or duplicate entities.

`docs/PROJECT_INFRA.md` — architecture and the `PB_*` class layout. Local IPs were replaced with environment variables; the current host is in `UPDATE_PROCEDURE.md`.

`docs/mcp_fix_spec.md` — MCP improvement spec and a description of the `PB_*` classes / PII filtering. This is a server specification, not a loading script.

`skills/people-balkans-analyst/SKILL.md` — analyst skill for agents using the PeopleBalkans MCP server `https://teamsbalkans.teamof.top/mcp` (search, dossier, events, connections, SPARQL).

`schemas/weaviate-pb-ollama.json` — `PB_*` schema of the local index (vectorizer `none`, vectors came from Ollama, snapshot 29 November 2026). On Oracle the schema is different (`text2vec-openai` through the gateway on port 18080) and is defined by the MCP code, not this file.

## What was deliberately left out, and why

- `*.nt` dumps, Weaviate backups and `weaviate_blocks_export.json` — large data snapshots, not tooling; they do not belong in the public repository.
- `server.py`, `server_hybrid.diff`, `server_safe_fixes.diff`, `docs_hybrid.diff` and the `server/` directory — MCP code and patches, kept separate from `ingest/`.
- One-off already-applied `fix_*.rq` / `fixes_*.rq` from `~/pb_dump` (including multi-megabyte transcript patches and `fixes_emails.rq`) — historical leftovers or email data, not templates.
- All `generate_*.py` / `ingest_*.py` scripts and event-specific `*.ttl` files from `~/Downloads/PeopleBalkans`, except the gitex example — one-off generators with hardcoded LAN addresses; `generate_xecut_rdf.py`, `xecut_events_graph.ttl` and `money_agent_hackathons_patch.ttl` are known to contain an outdated uuid for Pavel Katurov. The current pattern is `examples/gitex/`.
- `ingest_and_vectorize.py` — an earlier loader with hardcoded LAN URLs, superseded by `rebuild_vectors.py`.
- `Workflows/` — the tree only had a README and `.env.example`; the `01_Ingest`…`06_Deploy` directories were empty (the planned “mail → graph” pipeline was not included). The README also described parsing macOS Mail, which does not belong in public ingest.
- `sanitize_katurova.py`, `emails_raw.json`, `email_ctx.json`, `desc_from_email.json`, `emails_samples.md`, `pii_hits.json`, and `.eml`/`.rtf` mail — personal data.
- `validate.py` from the box — a one-off run that applied `fixes_safe.rq` to a local store; the check logic was partly moved into `scripts/checks.py` without writing to the graph.
- The production script `mcp/scripts/rebuild_vectors.py` (deployed as `/opt/peoplebalkans/app/scripts/rebuild_vectors.py`) depends on the `pb_mcp` package and stays in the MCP repository, not here. How to run it is described in `UPDATE_PROCEDURE.md`.
