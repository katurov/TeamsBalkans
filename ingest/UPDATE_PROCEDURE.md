# Procedure for loading and updating PeopleBalkans graph nodes

Production (29 November 2026): Fuseki dataset `PeopleBalkans` at `$FUSEKI_DATASET_URL`, Weaviate index on the same host, MCP `https://teamsbalkans.teamof.top/mcp`.

Do not put secrets in this file or in the repository. For Fuseki use `FUSEKI_USER` and `FUSEKI_PASS` from the environment (basic auth). For MCP checks use `PB_MCP_TOKEN`.

## 1. Order of work

The Fuseki graph is the only source of truth. Weaviate is a rebuildable index. The order is always:

1. A fresh graph backup (`GET /data` as N-Triples, `wc -l`).
2. A graph edit (`POST` SPARQL UPDATE to `/update`, expected response **204**).
3. Another dump and a check of the triple count against the expected figure (`DELETE n` / `INSERT m`).
4. Rebuild Weaviate from the graph (on Oracle — the command below, about 25 minutes; search degrades while it runs).
5. An MCP smoke test (`search`, `get_profile`) against already known entities.
6. If something is wrong — roll the graph back (`PUT /data` with the backup) and rebuild the index again.

Nothing is written to the live graph without the owner’s explicit consent and a fresh backup.

## 2. Access to Fuseki

```bash
set -a
# values belong only in a local .env, not in git
source .env
set +a

F="${FUSEKI_DATASET_URL}"   # https://<fuseki-host>/PeopleBalkans
AUTH=(-u "$FUSEKI_USER:$FUSEKI_PASS")
```

Dataset endpoints:

| Purpose | URL |
|---|---|
| SPARQL Query | `$F/query` (also `$F/sparql`) |
| SPARQL Update | `$F/update` |
| Graph Store (dump / replace) | `$F/data` |

## 3. Backup and rollback

### Backup before every change

```bash
TS=$(date +%Y%m%d-%H%M%S)
curl -fsS "${AUTH[@]}" -H 'Accept: application/n-triples' "$F/data" -o "backup-$TS.nt"
wc -l "backup-$TS.nt"
# Reference on 29 November 2026: 44995 lines.
```

### Applying a SPARQL Update

```bash
curl -sS "${AUTH[@]}" -D - -o /tmp/update.body \
  -H 'Content-Type: application/sparql-update' \
  --data-binary @patch.rq \
  "$F/update"
# Expected: HTTP/1.1 204 and an empty body.
```

### Reconciliation after the write

```bash
curl -fsS "${AUTH[@]}" -H 'Accept: application/n-triples' "$F/data" -o "after-$TS.nt"
wc -l "backup-$TS.nt" "after-$TS.nt"
# New lines ≈ (INSERT minus DELETE). See section 9.
# If the dump was made with pyoxigraph, compare wc -l only:
# the library lowercases language tags, so the text of the lines may not match.
```

### Rollback

```bash
curl -fsS "${AUTH[@]}" -X PUT -H 'Content-Type: application/n-triples' \
  --data-binary @"backup-$TS.nt" "$F/data"
# Then rebuild Weaviate again (section 10).
```

## 4. Adding people, events and documents

### 4.1. IRI scheme

Entity base: `https://teamsbalkans.teamof.top/entity/<prefix>_<slug>`.

A slug is Latin letters, digits and underscores (do not use non-Latin letters in the identifier: a generator once collapsed Cyrillic names into an empty `person_` node).

Prefixes actually used (unique subjects in the 29 November 2026 dump):

| Prefix | Purpose | Node count | Example |
|---|---|---|---|
| `person_` | person | 567 | `person_pavel_katurov` |
| `org_` | organisation | 418 | `org_startit` |
| `event_` | event | 273 | see below |
| `talk_` | talk | 310 | `talk_nobody_owes_you_a_retweet` |
| `loc_` | venue / place | 76 | `loc_beogradski_sajam` |
| `product_` | product | 2 | `product_blade_asi` |
| `doc_` **in the `/entity/` namespace** | public document | 26 | `entity/doc_gitexbelgrade_home` |
| `series_` | event series | 10 | `series_money_agent_hackathon` |
| `video_`, `session_`, `project_`, `topic_`, … | other types | — | follow existing nodes |

For **new** events prefer:

- `event_YYYY_MM_DD_<slug>` — a one-day event (96 of 273 events in the graph, e.g. `event_2023_10_26_codeference`);
- `event_YYYY_MM_<slug>` — a multi-day event, as with GITEX: `event_2027_05_gitex_ai_serbia`.

The graph also still has historical forms that should not be reused for new nodes: `event_ue_N` (52), `event_N` (50), and a free `event_<slug>` without a date (71).

Documents live in two namespaces:

- public cards and press releases — `https://teamsbalkans.teamof.top/entity/doc_<slug>`, type `pb:DocumentDescriptor`;
- text/transcripts for chunks — often `https://teamsbalkans.teamof.top/doc/doc_<slug>` or `…/doc/page_<slug>`.

Do not add new `https://teamsbalkans.teamof.top/doc/email_*` nodes (they still exist in the graph; they must not be carried into the index or into new edits).

Quotes: `https://teamsbalkans.teamof.top/quote/canonical/…` (`pb:CanonicalQuote`, text in `pb:canonicalText`) and occurrences `https://teamsbalkans.teamof.top/quote/occurrence/qocc_…`.

### 4.2. Identifier

```text
pb:uuid  =  schema:identifier  =  uuid5(NAMESPACE_URL, canonical_IRI)
```

The dump obeys this for all 994 entities that have a `pb:uuid`. Do not use a random `uuid4`: both the graph uuid and the Weaviate object id must be computed unambiguously from the IRI.

### 4.3. Which properties to set

Checked against the dump. “Required” means the node is considered broken without it; “recommended” is missing on some older nodes but should be set on new ones.

**Required**

- `rdf:type` — for people, organisations, events and places usually a pair `schema:Person` / `schema:Organization` / `schema:Event` / `schema:Place` and, where appropriate, a `pb:` class (`pb:Person`, `pb:Event`, `pb:Talk`, `pb:DocumentDescriptor`, and so on).
- `schema:name` — preferably with a language tag (`@en`, `@ru`, `@sr-Latn`, …). Not every older node in the graph has a tag; new nodes always should.
- `pb:uuid` and `schema:identifier` — as in 4.2.

**Strongly recommended**

- `schema:description` (present on 160 of 567 people and 343 of 453 events — new nodes should have it).
- `schema:url`, if there is a public page.
- `schema:alternateName` — aliases and spellings in other languages or scripts.
- `dcterms:source` — the IRI of a document **in this same graph** (almost all 1,123 values in the dump point at `teamsbalkans.teamof.top`, not at an external URL directly). Keep the external URL on the document itself in `schema:url`.
- `schema:sameAs` — external identities (Wikidata, DBpedia, a website). The graph has 135 such triples; the property is not mandatory.
- `owl:sameAs` — only for merging **internal** duplicates (59 triples). To state explicitly that two similar names are different people, use `owl:differentFrom`.

**By type**

- Event: `schema:startDate` and, if needed, `schema:endDate` typed as `xsd:date` (`"2027-05-25"^^xsd:date`); `schema:location`; organiser — `schema:organizer`; speakers — `schema:performer` plus the inverse `schema:performerIn` and `pb:speakerAt` on the person (these links are paired in the graph: 647 / 647 / 645).
- Person: `schema:jobTitle`, `schema:worksFor`.
- Document: `pb:accessPolicy` → `pb:Public`, `pb:docType` → e.g. `pb:Digital` (an IRI, not a literal).

Do not confuse `schema:sameAs` (external LOD) with `owl:sameAs` (an internal duplicate).

### 4.4. Text blocks for vector search

People, organisations and places go into the Weaviate class `PB_Entity`, events and talks into `PB_EventText`. Their text is taken from `schema:name`, `schema:alternateName`, `schema:description`, job titles and relations. A separate chunk for a person or an event is **not needed**.

Full-text search over transcripts and documents (`PB_DocumentBlock`) reads only this pattern from the graph (this is what the production script `/opt/peoplebalkans/app/scripts/rebuild_vectors.py` does):

```sparql
?doc pb:hasVectorBlock ?b .
?b schema:text ?text .
OPTIONAL { ?b pb:sequenceIndex ?seq }
OPTIONAL { ?b pb:isDeleted ?del }
FILTER NOT EXISTS { ?doc a schema:EmailMessage }
```

Blocks with `pb:isDeleted true` and documents of type `schema:EmailMessage` are not indexed.

The block IRI is deterministic:

```text
block_iri = urn:uuid:{ uuid5(NAMESPACE_URL, "{doc_iri}#chunk_{seq}") }
```

This has been verified on the blocks in the dump. A block usually also has:

- `schema:isPartOf` → the document;
- `pb:sequenceIndex`, `pb:charOffsetStart`, `pb:spanLength` (`xsd:integer`);
- `pb:uuid` / `schema:identifier` / often `pb:startVectorBlockId` — the hex uuid without the `urn:uuid:` prefix.

The document points at the block with `?doc pb:hasVectorBlock ?b`.

Canonical quotes are indexed in `PB_CanonicalQuote` from `pb:canonicalText` (the script drops short fragments such as a job title).

### 4.5. `INSERT DATA` template

```sparql
PREFIX schema: <https://schema.org/>
PREFIX pb:     <https://teamsbalkans.teamof.top/ontology/>
PREFIX rdf:    <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX xsd:    <http://www.w3.org/2001/XMLSchema#>
PREFIX dcterms: <http://purl.org/dc/terms/>

INSERT DATA {
  <https://teamsbalkans.teamof.top/entity/person_example> a schema:Person , pb:Person ;
    schema:name "Example Person"@en ;
    schema:name "Пример"@ru ;
    schema:alternateName "Example"@en ;
    schema:description "Short public bio."@en ;
    schema:jobTitle "Engineer"@en ;
    schema:worksFor <https://teamsbalkans.teamof.top/entity/org_example> ;
    schema:url <https://example.org/> ;
    pb:uuid "________-____-____-____-____________" ;
    schema:identifier "________-____-____-____-____________" .

  <https://teamsbalkans.teamof.top/entity/event_2027_01_15_example> a schema:Event , pb:Event ;
    schema:name "Example Meetup"@en ;
    schema:description "One-day meetup."@en ;
    schema:startDate "2027-01-15"^^xsd:date ;
    schema:location <https://teamsbalkans.teamof.top/entity/loc_example> ;
    schema:organizer <https://teamsbalkans.teamof.top/entity/org_example> ;
    schema:performer <https://teamsbalkans.teamof.top/entity/person_example> ;
    dcterms:source <https://teamsbalkans.teamof.top/entity/doc_example> ;
    pb:uuid "________-____-____-____-____________" ;
    schema:identifier "________-____-____-____-____________" .

  <https://teamsbalkans.teamof.top/entity/person_example>
    pb:speakerAt <https://teamsbalkans.teamof.top/entity/event_2027_01_15_example> ;
    schema:performerIn <https://teamsbalkans.teamof.top/entity/event_2027_01_15_example> .
}
```

Substitute real uuid5 values and existing IRIs for the venue, organisation and document. Look for duplicates before inserting (section 6).

### 4.6. A generator instead of hand-written SPARQL

For a batch of more than a few triples, follow the pattern of `examples/gitex/generate_gitex_patch.py`:

1. The script only **prepares** a `*_patch.rq` file, an expected-count file and a README. Until explicit approval it does **not** write to Fuseki.
2. It computes uuids as `uuid5(NAMESPACE_URL, IRI)`.
3. Locally it applies the `DELETE`/`INSERT` to a copy of the dump (rdflib) and checks the counts.
4. The patch includes both forward and inverse properties (`hasCommunityPartner` / `communityPartnerOf`, `performer` / `performerIn` / `speakerAt`).

Running the generator (the GITEX example has already been applied and is kept as a sample):

```bash
GRAPH_NT=/path/to/graph.nt python3 examples/gitex/generate_gitex_patch.py
```

## 5. Updating existing nodes

A targeted change is `DELETE` + `INSERT` in a single `WHERE`, so the node is not left without a name or a date:

```sparql
PREFIX schema: <https://schema.org/>

DELETE {
  ?s schema:description ?old .
}
INSERT {
  ?s schema:description "Updated public description."@en .
  ?s schema:alternateName "Also known as"@en .
}
WHERE {
  BIND(<https://teamsbalkans.teamof.top/entity/org_example> AS ?s)
  OPTIONAL { ?s schema:description ?old }
}
```

Add aliases with `schema:alternateName`. Do not create several `schema:name` values in the same language (`checks.py` flags that). Event dates are `xsd:date`, not a plain string.

Do not change the `pb:uuid` of an existing node: it is bound to the IRI.

## 6. How not to create a duplicate

Before inserting, query the graph by name, alias, external sameAs and slug:

```sparql
PREFIX schema: <https://schema.org/>
PREFIX rdfs:   <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl:    <http://www.w3.org/2002/07/owl#>

SELECT ?s ?p ?name WHERE {
  VALUES ?p { schema:name schema:alternateName rdfs:label schema:sameAs owl:sameAs }
  ?s ?p ?name .
  FILTER(CONTAINS(LCASE(STR(?name)), "example"))
}
```

Locally against a dump: `python3 scripts/dups.py --nt backup.nt`.

Do not create a second node “with almost the same name” and a new uuid. If the IRI should stay the same, edit its properties. If you find two nodes about the same thing:

1. Choose the canonical IRI (usually the richer one, or the one already widely linked).
2. Move the duplicate’s unique triples onto it (names as `alternateName`, links in both directions).
3. Set `owl:sameAs` between them if you keep the old IRI for a while; otherwise delete the duplicate entirely (section 7).
4. Do not recompute the canonical node’s uuid.
5. Rebuild Weaviate: object ids are computed from the IRI, so the duplicate’s card will disappear from the index.

## 7. Deleting obsolete nodes

Delete **both directions** of triples, or dangling references will remain (`scripts/checks.py` counts them). If the node had text blocks, delete the blocks themselves as well.

```sparql
PREFIX pb:     <https://teamsbalkans.teamof.top/ontology/>
PREFIX schema: <https://schema.org/>

DELETE {
  ?s ?p ?o .
  ?x ?q ?s .
  ?b ?bp ?bo .
  ?y ?z ?b .
}
WHERE {
  BIND(<https://teamsbalkans.teamof.top/entity/doc_obsolete> AS ?s)
  ?s ?p ?o .
  OPTIONAL { ?x ?q ?s }
  OPTIONAL {
    ?s pb:hasVectorBlock ?b .
    ?b ?bp ?bo .
    OPTIONAL { ?y ?z ?b . FILTER(?y != ?s) }
  }
}
```

After deletion — reconcile with `wc -l` and rebuild the index. To avoid rebuilding every class, see `--only` in section 10.

## 8. Relation conventions

These rules are already established in the graph (checked on the GITEX dump and on `pb:hasHost`):

- `pb:hasHost` / `pb:hostOf` are **people who host or emcee** (in all 16 uses the object is a `person_…`), not a venue and not a host organisation. Write the organiser as `schema:organizer` and an institutional partner as `schema:partner`.
- Exhibitors and delegations at a venue are `schema:attendee` (GITEX records `product_blade_asi` and companies this way; Codeference uses `delegation_…`). Do not confuse them with speakers (`schema:performer` / `pb:speaker` / `pb:hasSpeaker`).
- Media partners use the pair `pb:hasCommunityPartner` / `pb:communityPartnerOf` (this is how GITEX and the Grok Bot hackathon are recorded). Technical partners have a separate pair, `pb:hasTechPartner` / `pb:techPartnerOf`.
- Sponsorship is `schema:sponsor` and the inverse `pb:sponsorOf` (189 / 118 in the graph).

## 9. Count reconciliation

As in `examples/gitex/gitex_expected_counts.txt`:

```text
DELETE DATA triples:          9
INSERT DATA triples:          559
was:                          44445
expected after apply:         44445 - 9 + 559 = 44995
```

After a live `POST`, compare `wc -l` of the new dump with the backup, not only with a historical number. If some of the `INSERT` triples were already in the graph, the net growth will be smaller — compute that in advance on a copy of the dump (rdflib or pyoxigraph), as the GITEX generator does.

## 10. Rebuilding Weaviate

### Production (Oracle)

The script lives in the MCP image, not in this `ingest/` folder. By default it **writes immediately**: it drops the selected `PB_*` classes and recreates them; Weaviate computes vectors with `text2vec-openai` through the gateway at `127.0.0.1:18080`. No model key needs to be placed in this script.

```bash
cd /opt/peoplebalkans

# full rebuild of all PB_* classes (~25 min; search degrades meanwhile)
docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py

# only count objects, do not write to Weaviate
docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py --dry-run

# only the named classes (the others are left untouched)
docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py --only PB_EventText
docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py --only PB_Entity PB_EventText

# dump the built objects as JSONL without vectors (can be combined with --dry-run)
docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py --dry-run --dump /tmp/pb_objects.jsonl
```

Allowed names for `--only`: `PB_Entity`, `PB_EventText`, `PB_DocumentBlock`, `PB_CanonicalQuote`.

After a successful run the log will show `count PB_* = …`. Reference figures on 29 November 2026: `PB_Entity` 1313, `PB_EventText` 684, `PB_DocumentBlock` 1582, `PB_CanonicalQuote` 103.

### Local index with Ollama (not production)

`scripts/rebuild_vectors_legacy_ollama.py` in this folder (renamed from `rebuild_vectors.py` to avoid confusion with the production `mcp/scripts/rebuild_vectors.py`) is the earlier variant: embeddings via Ollama `bge-m3`, Weaviate classes with `vectorizer: none`. **The default is dry-run**; writing happens only with `--apply`. You need `FUSEKI_DATASET_URL` (or `FUSEKI_QUERY_URL`), `WEAVIATE_URL` and `OLLAMA_EMBED_URL`.

```bash
python3 scripts/rebuild_vectors_legacy_ollama.py --dry-run
python3 scripts/rebuild_vectors_legacy_ollama.py --apply --model bge-m3:latest \
  --classes PB_Entity,PB_EventText,PB_DocumentBlock,PB_CanonicalQuote
```

Do not run this script on production Oracle: the vectoriser schema there is different.

## 11. MCP smoke test

After rebuilding the index, check already known facts, for example GITEX AI Belgrade, Pavel Katurov’s talks, and Startit.

```bash
# is the service up
curl -fsS https://teamsbalkans.teamof.top/health

# then an MCP client with header Authorization: Bearer $PB_MCP_TOKEN
# against https://teamsbalkans.teamof.top/mcp  (e.g. PB_TOKEN=$PB_MCP_TOKEN python mcp/scripts/mcp_smoke.py)
# tools: search, get_profile (and find_events, connections if needed).
```

If the answer does not match the graph, do not “fix” the index by hand: check the Fuseki dump and roll back as in section 3 if needed.

## 12. Personal data

Do not put email addresses, phone numbers, private addresses, email bodies, invite links, PINs or similar identifiers into the graph (and still less into new `schema:text` chunks). The owner’s mailbox is read only as a source of the substance of a talk; what is stored is the substance of the talk, not the correspondence. Owners, the director and the finances of VIAI were not added to the graph — that rule still stands.

Existing `schema:EmailMessage` / `doc/email_*` nodes in the dump are not indexed (the production rebuild filters them out) and must not be extended.
