> Data-model architecture (Fuseki graph + Weaviate `PB_*` classes). Historical LAN addresses have been replaced with environment-variable names (see `.env.example`). The current procedure for editing the production graph on Oracle is in `UPDATE_PROCEDURE.md`.
>
> If Redis is used as a shared queue, do not flush it (`FLUSH*`) — it may hold data from other projects.

# PROJECT_INFRA.md — Infrastructure map and operating rules for PeopleBalkans

This document describes the actual infrastructure, the entities that have been created, service addresses, data formats and interaction rules for agents and workers of the **PeopleBalkans** project, in accordance with the specification in [RDFREADME.md](RDFREADME.md).

---

## 1. Service and host summary

| Service | Host and port | Protocol / authentication | Role in the project |
|---|---|---|---|
| **Apache Jena Fuseki** | `${FUSEKI_BASE_URL}` | HTTP / SPARQL 1.1<br>Auth: `anon` (open) | **Knowledge Core:** store for the knowledge graph, ontologies, facts (`FactAssertion`), documents, quotes and events. |
| **Weaviate** | `${WEAVIATE_URL}`<br>gRPC: `${WEAVIATE_GRPC_HOST}` | REST / GraphQL / gRPC<br>Auth: open | **Vector & RAG Engine:** search over names, event texts, quotes and document chunks. |
| **Ollama (Embeddings)** | `${OLLAMA_URL}` | REST (`/api/embed`)<br>GPU VRAM acceleration | **Local embedding generator:** model `bge-m3:latest` (1024 dimensions, multilingual). |
| **Redis** | `${REDIS_HOST}:${REDIS_PORT}` | RESP (Redis 8.0.2)<br>Auth: open | **Task Queue & In-Memory Store:** task queue (Single Writer), SPARQL-query cache, event log. |

---

## 2. Apache Jena Fuseki: dataset `/PeopleBalkans`

The **`/PeopleBalkans`** dataset is isolated from other projects and runs on the TDB2 engine.

### 📍 Dataset endpoints:
- **SPARQL Query (read):** `${FUSEKI_DATASET_URL}/sparql` (or `/query`)
- **SPARQL Update (write/delete):** `${FUSEKI_DATASET_URL}/update`
- **Graph Store Protocol (GSP, upload/download of RDF files):** `${FUSEKI_DATASET_URL}/data?default`
- **Server admin API:** `${FUSEKI_BASE_URL}/$/...`

### 📦 Graphs already loaded:
The following graphs have already been loaded and merged into the dataset:
1. `locations.ttl` — spatial catalogue: continents, countries, cities, venues and stages.
2. `events_graph.ttl` — events, meetups, conferences, dates and descriptions.
3. `knowledge_graph_teamsbalkans.ttl` — facts (`FactAssertion`), speakers, organisations, talks, canonical quotes (`CanonicalQuote`), quote occurrences (`QuoteOccurrence`), document descriptors.
*Current graph size:* **17,630+ triples**.

### 🏷️ Namespaces (Prefixes):
```turtle
@prefix assertion:   <https://teamsbalkans.teamof.top/assertion/> .
@prefix doc:         <https://teamsbalkans.teamof.top/doc/> .
@prefix ent:         <https://teamsbalkans.teamof.top/entity/> .
@prefix ont:         <https://teamsbalkans.teamof.top/ontology/> .
@prefix quote_canon: <https://teamsbalkans.teamof.top/quote/canonical/> .
@prefix quote_occ:   <https://teamsbalkans.teamof.top/quote/occurrence/> .
@prefix worker:      <https://teamsbalkans.teamof.top/worker/> .
@prefix user:        <https://teamsbalkans.teamof.top/user/> .
@prefix schema:      <https://schema.org/> .
@prefix skos:        <http://www.w3.org/2004/02/skos/core#> .
@prefix dcterms:     <http://purl.org/dc/terms/> .
@prefix prov:        <http://www.w3.org/ns/prov#> .
```

---

## 3. Weaviate: isolated `PB_*` classes

To avoid collisions with other projects, four dedicated classes with the `PB_` prefix were created.
All classes are configured with `vectorizer: "none"` — dense vectors (1024 floats) are computed by the local `bge-m3:latest` model in Ollama and supplied at insert time.

```
       Weaviate (${WEAVIATE_URL})                     Fuseki (${FUSEKI_BASE_URL})
 ┌───────────────────────────────────────┐            ┌──────────────────────────────────┐
 │ PB_Entity                             │            │ ent:loc_* / ent:person_* / ...   │
 │ • name, category, synonyms            │            │ • schema:name, rdfs:label        │
 │ • fuseki_uri ─────────────────────────┼───────────►│ • schema:Place, schema:Person    │
 └───────────────────────────────────────┘            └──────────────────────────────────┘
 ┌───────────────────────────────────────┐            ┌──────────────────────────────────┐
 │ PB_EventText                          │            │ ent:event_* / ent:talk_*         │
 │ • title, text_chunk, event_type, date │            │ • schema:Event, schema:startDate │
 │ • fuseki_uri ─────────────────────────┼───────────►│ • schema:description, location   │
 └───────────────────────────────────────┘            └──────────────────────────────────┘
 ┌───────────────────────────────────────┐            ┌──────────────────────────────────┐
 │ PB_DocumentBlock                      │            │ doc:doc_*                        │
 │ • content, sequence_index, token_count│            │ • ont:DocumentDescriptor         │
 │ • document_uri ───────────────────────┼───────────►│ • ont:canonicalUrn               │
 └───────────────────────────────────────┘            └──────────────────────────────────┘
 ┌───────────────────────────────────────┐            ┌──────────────────────────────────┐
 │ PB_CanonicalQuote                     │            │ quote_canon:qc_*                 │
 │ • canonical_text, text_sha256         │            │ • ont:CanonicalQuote             │
 │ • canonical_quote_uri ────────────────┼───────────►│ • ont:canonicalText, textSha256  │
 └───────────────────────────────────────┘            └──────────────────────────────────┘
```

### 1. `PB_Entity` (names, titles, places, speakers, organisations)
Used for entity linking and fast fuzzy/vector search over entity names:
- `fuseki_uri` (`text`): entity URI in Fuseki (`https://teamsbalkans.teamof.top/entity/...`)
- `name` (`text`): official name (`schema:name`, `rdfs:label`)
- `category` (`text`): category (`Person`, `Organization`, `Place`, `City`, `Venue`, `Talk`, `Event`)
- `synonyms` (`text[]`): alternative names, aliases (`skos:altLabel`)
- `description` (`text`): short description or biography
- `metadata_json` (`text`): serialised extra attributes (city, country, roles)

### 2. `PB_EventText` (event, talk and transcript texts)
Used to search the semantic description of events and talks:
- `fuseki_uri` (`text`): URI of the event/talk node in Fuseki
- `event_uri` (`text`): URI of the parent event
- `talk_uri` (`text`): URI of the specific talk (if applicable)
- `title` (`text`): event title or talk topic
- `text_chunk` (`text`): fragment of a description, announcement or transcript
- `event_type` (`text`): type (Conference, Meetup, Hackathon, Panel)
- `date` (`text`): date held (`schema:startDate`)
- `location_name` (`text`): place / venue name
- `metadata_json` (`text`): accompanying metadata

### 3. `PB_DocumentBlock` (document chunks from `documents/`)
Used for hybrid RAG search over immutable text blocks:
- `document_urn` (`text`): canonical URN (`urn:github:...` from `manifest.json`)
- `document_uri` (`text`): descriptor URI in Fuseki (`https://teamsbalkans.teamof.top/doc/...`)
- `content` (`text`): immutable block / chunk text
- `sequence_index` (`int`): strict chunk sequence number in the document (0..N)
- `section_metadata` (`text`): section headings, context
- `token_count` (`int`): length in tokens
- `is_deleted` (`boolean`): soft-delete flag

### 4. `PB_CanonicalQuote` (canonical quotes for deduplication)
Used with the Split Quote Pattern to check for duplicate quotes:
- `canonical_quote_uri` (`text`): quote URI in Fuseki (`https://teamsbalkans.teamof.top/quote/canonical/...`)
- `canonical_text` (`text`): normalised quote text
- `text_sha256` (`text`): SHA-256 hash of the text
- `is_deleted` (`boolean`): soft-delete flag

---

## 4. Ollama: embedding model `bge-m3:latest`

- **Endpoint:** `${OLLAMA_EMBED_URL}`
- **Model:** `bge-m3:latest`
- **Dimension:** `1024` (float32)
- **Acceleration:** 100% in GPU VRAM (inference time ~49 ms per item in a batch).
- **Languages supported:** Serbian (Latin and Cyrillic), Russian, English.

### Example vectorisation request (Python):
```python
import urllib.request, json

def get_embeddings(texts: list[str]) -> list[list[float]]:
    url = "${OLLAMA_EMBED_URL}"
    payload = json.dumps({"model": "bge-m3:latest", "input": texts}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())["embeddings"]
```

---

## 5. Redis: queues and worker coordination

- **Host:** `${REDIS_HOST}:${REDIS_PORT}`, database `0` (access is configured via the environment; do not put the password in the repository).
- **Recommended queue keys:**
  - `pb:tasks:ingest` (List) — queue of files/documents for chunking and indexing.
  - `pb:tasks:extract_facts` (List) — queue of texts for LLM fact extraction.
  - `pb:cache:sparql:<hash>` (String) — cache of heavy SPARQL queries with a TTL.
  - `pb:lock:fuseki_writer` (String) — mutex for the Single Writer during bulk loads.

---

## 6. Pipeline implementation rules (Ingestion & RAG)

### Rule 1: Single Writer and persistence order (Invariants)
1. First the chunk is vectorised with Ollama `bge-m3`.
2. The chunk is stored in Weaviate `PB_DocumentBlock` (it receives a UUID).
3. When a quote is detected, cosine similarity is checked in Weaviate `PB_CanonicalQuote`:
   - If $\ge 0.95$, an existing `quote_canon:*` is attached.
   - Otherwise a new `quote_canon:*` is created in Weaviate and Fuseki.
4. `quote_occ:*` occurrences in Fuseki must contain:
   - `ont:charOffsetStart` and `ont:spanLength`
   - `ont:startVectorBlockId` (the block UUID from Weaviate `PB_DocumentBlock`).
5. `ont:FactAssertion` facts must have:
   - `ont:confidence` (0.0 .. 1.0)
   - `ont:status` (`ont:Verified`, `ont:Clean`, `ont:Raw`)
   - `ont:accessPolicy` (`ont:Public`, `ont:Internal`)
   - `ont:isDeleted false`
   - `ont:version 1`

### Rule 2: Two-sided RAG (Query Workflow)
1. **Graph-first (search by entities and relations):**
   - User query $\to$ vector search over `PB_Entity` in Weaviate $\to$ obtain `fuseki_uri` $\to$ SPARQL query to Fuseki with a temporal filter $\to$ extract related facts and supporting quotes.
2. **Text-first (search over texts and transcripts):**
   - User query $\to$ hybrid search over `PB_EventText` or `PB_DocumentBlock` in Weaviate $\to$ obtain `fuseki_uri` or `document_uri` $\to$ request factual context from Fuseki by URI.
3. **Access calculation:** the resulting confidentiality level of the answer is computed as:
   $$\text{Resulting Access Policy} = \max_i (\text{Fact}_i.\text{accessPolicy})$$
