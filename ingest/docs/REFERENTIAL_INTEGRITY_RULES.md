# Referential integrity rules for the graph and the vector store (PeopleBalkans)

This document defines the mandatory architectural rules for keeping the knowledge graph (Apache Jena Fuseki, RDF/SPARQL) and the vector database (Weaviate) in sync and referentially consistent.

---

## 1. Architectural data model

The PeopleBalkans stack uses two complementary storage layers:
1. **Relational semantic graph (Apache Jena Fuseki)** — the source of truth for structure, links, W3C ontologies, facts and exact predicates (`https://teamsbalkans.teamof.top/ontology/`, `schema.org`).
2. **Semantic vector index (Weaviate)** — the search engine for hybrid search (BM25 + dense vectors from Ollama `bge-m3:latest`) over these classes:
   - `PB_Entity` — people, companies, organisations, places, hackathon projects.
   - `PB_EventText` — events, conferences, meetups, talks, sessions, workshops.
   - `PB_CanonicalQuote` — cleaned canonical quotes.
   - `PB_DocumentBlock` — segmented blocks of documents and talk transcripts.

---

## 2. Key referential-integrity rules

### RULE 1: Deterministic entity identifiers (UUIDv5)
* It is **forbidden** to use random UUIDs (`uuid4()`) or auto-increment IDs when storing entities in Weaviate.
* **Every Weaviate object MUST** have a deterministic ID computed from its canonical URI in the RDF graph:
  $$\text{Object\_ID} = \text{uuid5}(\text{NAMESPACE\_URL}, \text{canonical\_uri})$$
* **For text chunks of documents and transcripts:**
  $$\text{Chunk\_ID} = \text{uuid5}(\text{NAMESPACE\_URL}, f"\{doc\_uri\}\#chunk\_\{seq\_idx\}")\$$
* **Goal:** Idempotency, unambiguous dereference, and the ability for any agent to compute an entity’s Weaviate ID from its graph URI alone.

---

### RULE 2: Mandatory reverse links Weaviate $\rightarrow$ Fuseki
Every object of every Weaviate class must carry a reverse link to the canonical graph subject:
- In `PB_Entity`: property `fuseki_uri` (type `text`, exact node URL).
- In `PB_EventText`: property `fuseki_uri`, plus `event_uri` (parent event) and `talk_uri` (talk URI).
- In `PB_CanonicalQuote`: property `canonical_quote_uri`.
- In `PB_DocumentBlock`: properties `document_uri` and `document_urn`.
* **Validation:** Any `fuseki_uri` in Weaviate must resolve via SPARQL (`SELECT ?p ?o WHERE { <fuseki_uri> ?p ?o }`) with no dangling pointers.

---

### RULE 3: Forward links Fuseki $\rightarrow$ Weaviate
* Quote-occurrence nodes (`ont:QuoteOccurrence`) get an explicit link to the vector chunk:
  ```turtle
  <https://teamsbalkans.teamof.top/quote/occurrence/qocc_123>
      ont:startVectorBlockId "chunk-uuid-in-weaviate" ;
      ont:charOffsetStart 1250 ;
      dcterms:source <https://teamsbalkans.teamof.top/doc/doc_manifest_01> .
  ```
* The link is computed deterministically: the chunk is chosen by `chunk.start <= charOffsetStart < chunk.end`.
* Graph entity nodes may optionally store `pb:uuid "<uuid5>"`.

---

### RULE 4: Semantic enrichment of vectors with graph relations (Graph Enrichment)
When embedding an entity or event you **must not** vectorise the bare name alone. The script must walk adjacent graph edges and synthesise contextual text (`text_to_embed`):
- **For people:** add the organisation (`schema:worksFor`), job title (`schema:jobTitle`) and talks (`schema:performerIn` / `schema:performer`).
- **For events and talks:** add speakers (`schema:performer`), the parent event (`schema:isPartOf` / `schema:superEvent`), the date (`schema:startDate`) and the venue (`schema:location`).
- **For locations:** add the address (`schema:address`), city (`pb:city`), country (`pb:country`) and parent geo-objects (`schema:containedInPlace`).
- Structured relations must also be recorded in `metadata_json`.

---

### RULE 5: Idempotent UPSERT and role merge (Safe Merge)
* On a reload or update the script checks whether the `uuid` already exists in Weaviate (`GET /v1/objects/{uuid}`).
* If the object already exists:
  - A duplicate `POST` is **forbidden** (it causes a 422/500 collision).
  - Perform `PUT /v1/objects/{uuid}` and merge metadata (for example, extend the description: a person may be a speaker at one meetup and a mentor at a hackathon).

---

### RULE 6: Full ontology-type coverage in the selection
* **Talks:** In the graph, talks may have types `ont:Talk`, `schema:CreativeWork`, `pb:Workshop` and **not** have type `schema:Event`. A session-vectorisation query must use a union:
  ```sparql
  WHERE {
    { ?s a schema:Event }
    UNION
    { ?s a <https://teamsbalkans.teamof.top/ontology/Talk> }
    UNION
    { ?s a <https://teamsbalkans.teamof.top/ontology/Workshop> }
    UNION
    { ?s a <https://teamsbalkans.teamof.top/ontology/Stage> }
  }
  ```
* **Locations and venues:** Every `schema:Place`, `schema:Hotel`, `schema:City` and `schema:Country` must be vectorised into `PB_Entity` (category `Place`).
* **Aliases (`owl:sameAs`):** Alternative URIs of venues and entities linked with `owl:sameAs` are aggregated in the `synonyms` array of the canonical Weaviate object, so search works for any synonym.
