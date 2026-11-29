# Architecture of the ontological system (Knowledge Graph & Evidence Pipeline)

The system is designed to extract, enrich and verify facts from heterogeneous documents and to provide structured context (a knowledge graph with exact evidence quotes and archival locators) for an LLM.

---

## 1. Architectural map of the stores

The architecture is split into specialised layers for storage, indexing, reasoning and audit:

| Layer | Purpose | Technology | Role and capabilities |
|---|---|---|---|
| **Knowledge Core** | Storage of fact assertions, ontologies, document metadata, canonical quotes, locators and temporal intervals | **Apache Jena Fuseki** | SPARQL 1.1 Endpoint, RDF/OWL, W3C SHACL validation, graph lookups (1-hop / multi-hop / Property Paths), the `FactAssertion`, `CanonicalQuote`, `QuoteOccurrence` graph model and direct semantic edges (`Dual Graph`). In **v1** it stores both the current state and historical intervals (`validFrom`/`validTo`) and a change audit (`createdAt`, `version`, `isDeleted`). |
| **Vector search and deduplication (Vector & RAG Engine)** | Full-text and semantic search over chunks, vector deduplication of quotes with soft-delete support | **Weaviate** | **A single vector engine with two specialised collections:**<br>• `QuotesCollection`: deduplication of canonical quotes by a local model (`FastEmbed / BGE-small`) filtered with `is_deleted = false`.<br>• `BlocksCollection`: hybrid search over chunks (OpenAI `text-embedding-3-large` + BM25) + `NVIDIA Rerank` reranking (Cross-Encoder) filtered with `is_deleted = false`. |
| **Document originals** | Store for source files | **URI Storage (S3 / MinIO / Local FS / Git)** | Storage under stable URIs, immutability of originals, access on demand. |
| **Event log and audit (Audit & Event Store)** | Storage of an external revision history and state snapshots (v2 outlook) | **Fuseki (v1) / PostgreSQL / Kafka (v2+)** | In **v1**, audit and historical queries run directly in Fuseki on the fields `validFrom`/`validTo` and `isDeleted`/`version`. For high load (v2+) this is moved to PostgreSQL/Kafka for Event Sourcing and retrospective investigation of hallucinations. |

---

## 2. ER diagram of entities, cardinalities and system fields

The architectural data model is based on explicit fact instances (**Fact Assertion Entity**), a split of quotes into canonical text and physical occurrences (**Split Quote Pattern**), immutable chunks and full traceability:

```mermaid
erDiagram
    FACT_ASSERTION ||--o{ QUOTE_OCCURRENCE : "supported by a quote occurrence (0..N)"
    FACT_ASSERTION ||--o{ DOCUMENT_DESCRIPTOR : "refers to a source document (0..N)"

    CANONICAL_QUOTE ||--|{ QUOTE_OCCURRENCE : "has physical occurrences (1..N)"
    CANONICAL_QUOTE ||--|| WEAVIATE_QUOTE : "is indexed for deduplication (1:1)"

    DOCUMENT_DESCRIPTOR ||--o{ QUOTE_OCCURRENCE : "contains a quote occurrence (0..N)"
    DOCUMENT_DESCRIPTOR ||--o{ WEAVIATE_BLOCK : "is split into immutable chunks (0..N, if a file exists)"

    QUOTE_OCCURRENCE ||--o| WEAVIATE_BLOCK : "is bound to the starting chunk (0..1)"

    USER_AGENT ||--o{ FACT_ASSERTION : "created / updated / verified"
    USER_AGENT ||--o{ DOCUMENT_DESCRIPTOR : "curator / owner"
    USER_AGENT ||--o{ QUOTE_OCCURRENCE : "extracted / confirmed"

    FACT_ASSERTION {
        uri id PK "URI of the fact assertion (assertion:01J7... based on ULID)"
        uri subject "Canonical subject (IRI)"
        uri predicate "Canonical predicate (IRI)"
        term object "Canonical object (IRI or Literal)"
        enum origin "Automated | Archival | Bibliographic | Museum | ExternalLaw | Technical | Manual"
        enum status "Raw | Clean | Verified | Contradicted | Duplicate | Deprecated"
        float confidence "Confidence score (0.0 - 1.0)"
        enum access_policy "Public | Internal | RestrictedByAgreement | Confidential"
        temporal valid_from "Start of the fact’s validity (date | gYear | gYearMonth | dateTime | string)"
        temporal valid_to "End of the fact’s validity (date | gYear | gYearMonth | dateTime | string)"
        temporal earliest_begin "Early bound of a fuzzy start (for historical intervals)"
        temporal latest_end "Late bound of a fuzzy end (for historical intervals)"
        uri temporal_context FK "Link to a period/era entity (ent:hellenistic_period)"
        datetime created_at "Time the record was created in the system"
        uri created_by FK "user:id or worker:ExtractionWorker_v1"
        datetime updated_at "Time of last update"
        uri updated_by FK "user:id or worker:FactCleaningWorker"
        datetime verified_at "Time of verification"
        uri verified_by FK "user:id or worker:VerificationWorker"
        int version "Record version (optimistic lock)"
        boolean is_deleted "Soft delete"
    }

    CANONICAL_QUOTE {
        uri id PK "Canonical quote URI in Fuseki (quote_canon:01J7...)"
        text canonical_text "Normalised quote text"
        string text_sha256 "SHA-256 hash of the normalised text"
        datetime created_at "Time the quote was first recorded"
        boolean is_deleted "Soft delete"
    }

    QUOTE_OCCURRENCE {
        uri id PK "URI of the quote occurrence in the document (quote_occ:01J7...)"
        uri canonical_quote_id FK "Link to CANONICAL_QUOTE"
        uri source_document_id FK "Link to DOCUMENT_DESCRIPTOR"
        string exact_text "Exact fragment text in the source"
        string folio "Archival folio (e.g. '127')"
        enum folio_side "recto | verso (л. / л. об.)"
        int line_number "Line number in the archival file"
        int page_number "Page number (for books and publications)"
        uuid start_weaviate_block_id FK "Link to the starting chunk in Weaviate"
        int char_offset_start "Start offset of the quote in the starting chunk"
        int span_length "Full length of the quote in characters"
        datetime created_at "Time the occurrence was recorded"
        uri created_by FK "user:id or worker:QuoteExtractor"
        boolean is_deleted "Soft delete"
    }

    WEAVIATE_QUOTE {
        uuid id PK "Weaviate Object ID in QuotesCollection (UUIDv4/ULID)"
        uri canonical_quote_uri FK "Link to CANONICAL_QUOTE in Fuseki"
        text canonical_text "Text for vector search"
        vector embedding_local "Vector from the local model (FastEmbed / BGE-small)"
        boolean is_deleted "Soft-delete flag to exclude from search"
    }

    WEAVIATE_BLOCK {
        uuid id PK "Weaviate Object ID in BlocksCollection (UUIDv4/ULID)"
        uri document_urn FK "Link to DOCUMENT_DESCRIPTOR"
        text content "Immutable block / chunk text"
        vector embedding_openai "OpenAI vector (text-embedding-3-large)"
        int sequence_index "Strict chunk sequence number in the document (0..N)"
        json section_metadata "Headings, page numbers, section type"
        int token_count "Number of tokens in the block"
        boolean is_deleted "Soft-delete flag to exclude from search"
    }

    DOCUMENT_DESCRIPTOR {
        uri id PK "Document URI/URN (s3://..., urn:archive:..., urn:isbn:..., urn:git:...)"
        string title "Title of the document / file / book / PR / ADR"
        enum doc_type "Digital | Archival | Book | MuseumObject | Legislation | Scholarly | DecisionRecord | SourceCode | CommunicationMessage | TechnicalReport"
        enum access_policy "Public | Internal | RestrictedByAgreement | Confidential"
        string custodian_uri "user@host/path (for private files or internal repositories)"
        string contact_person "Email/contact of the custodian or author"
        string checksum "SHA-256 hash of the file (if there is an immutable original)"
        string file_uri "Link to S3/disk/Git storage (if a file exists)"
        json archival_meta "Fonds, inventory, file, repository (ISAD(G))"
        json biblio_meta "ISBN, BBK/UDC, library call number, publisher"
        json museum_meta "Inventory no., Goskatalog, museum (CIDOC-CRM)"
        json digital_source_meta "Repository, commit SHA, PR ID, Issue ID, Slack/Discord channel, RFC ID"
        json lab_meta "Lab protocol, sample number, certification body (for wine/chemistry)"
        datetime created_at "Time the document was registered in the system"
        uri created_by FK "user:id or worker:DocIngestion"
        datetime updated_at "Time the metadata was changed"
        uri updated_by FK "user:id"
        int version "Metadata version"
        boolean is_deleted "Soft delete"
    }

    USER_AGENT {
        uri id PK "user:id or worker:name"
        enum agent_type "HumanUser | AIWorker | ExternalService"
        string name "Expert's full name or worker name"
        string email_or_endpoint "Email or service endpoint"
        string role "Curator / Historian / Sommelier / Architect / Extraction worker / Administrator"
    }
```

---

## 3. Temporality model (Valid Time), audit and lifecycle

### 3.1. A pragmatic temporality model (Valid Time and fuzzy intervals)
A flexible temporality model is used in the Jena Fuseki graph:
* **Calendar and historical time (Valid Time):**
  * `valid_from` / `valid_to` — reflect the period during which the fact is true in the real world. They support exact dates (`xsd:date`), years (`xsd:gYear`), months (`xsd:gYearMonth`), timestamps (`xsd:dateTime`) and the EDTF string standard (ISO 8601-2).
  * `earliest_begin` / `latest_end` — numeric/calendar bounds for fuzzy periods (“c. 1350”, “no later than 1240”), which allow strict temporal filters in SPARQL.
  * `temporal_context` — a link to an era/period entity (`ent:hellenistic_period`, `ent:soviet_era`) for facts tied to historical events rather than exact dates.
* **Separating fact time from domain dates:**
  * `validFrom`/`validTo` on `FactAssertion` denote only *the time during which the assertion itself is true*.
  * Domain-specific dates (a wine `vintageYear`, a `drinkingWindow`, an ADR `decisionDate`) are modelled as separate properties of the target entities.

### 3.2. Audit, reproducibility and architectural evolution (v1 $\to$ v2)
* **In version v1 (Fuseki + Weaviate + queue scripts):**
  * Fuseki stores both current facts and historical intervals (`validFrom`/`validTo`), as well as a system audit (`created_at`, `created_by`, `updated_at`, `version`, `is_deleted`).
  * Facts are not overwritten in place: when a fact changes, the old version is closed with a `validTo` date or marked `is_deleted = true`, and a new one is inserted with the next `version`.
  * This makes it possible to run temporal queries (“As-Of” and historical slices) directly with SPARQL 1.1, without a third-party database.
* **In version v2+ (enterprise scale when moving to multi-threaded writes):**
  * The full change log is moved to PostgreSQL/Kafka (Transactional Outbox / Event Sourcing) for distributed audit and analytics.

### 3.3. System governance and audit fields (Governance & Audit)

| Field group | Fields | Purpose |
|---|---|---|
| **Authorship audit** | `created_at`, `created_by`<br>`updated_at`, `updated_by` | Full traceability: who entered the fact, document or quote, and when (a person or an AI-worker version). |
| **Verification** | `verified_at`, `verified_by`<br>`status`, `confidence` | An assessment of fact quality and a record of expert review. |
| **Historical time (Valid Time)** | `valid_from`, `valid_to`<br>`earliest_begin`, `latest_end`<br>`temporal_context` | Exact, approximate, interval or epoch bounds of the fact’s truth in the real world. |
| **Lifecycle** | `is_deleted`, `version` | Soft delete in every store and optimistic locking. |
| **Access classification** | `access_policy` | Confidentiality classification of the source document and of the fact. |

---

## 4. Data linking, transactional integrity and the RAG pipeline

```
  🏛️ Apache Jena Fuseki (Knowledge Core)                     ⚡ Weaviate (Vector & RAG Engine)
┌──────────────────────────────────────────────────┐          ┌───────────────────────────────────────────────┐
│ assertion:fact_01J7N4B2... a ont:FactAssertion ; │          │ [QuotesCollection] (Model: FastEmbed/BGE)     │
│   ont:subject ent:mid_ru ;                       │          │ Object ID: "01J7XYZ..." (ULID/UUIDv4)         │
│   ont:predicate ont:requiresCredential ;         │          │ • canonical_text: "..."                       │
│   ont:object ent:diplomatic_exam ;               │          │ • canonical_quote_uri: <quote_canon:01J7...>  │
│   ont:validFrom "1914-01-01" ;                   │          │ • is_deleted: false                           │
│   ont:hasEvidenceQuote quote_occ:01J7OCC99... ───┼─┐        └───────────────────────────────────────────────┘
│                                                  │ │
│ quote_occ:01J7OCC99... a ont:QuoteOccurrence ;   │ │        ┌───────────────────────────────────────────────┐
│   ont:hasCanonicalQuote quote_canon:01J7... ─────┼─┴───────►│ [BlocksCollection] (OpenAI + BM25 + NVIDIA)   │
│   dcterms:source doc:garf_f159_op749_d1544 ;     │          │ Object ID: "7c9e6679-..." (UUIDv4/ULID)       │
│   ont:folio "127" ; ont:lineNumber 9 ;           │          │ • content: "..."                              │
│   ont:startVectorBlockId "7c9e6679-..." ─────────┼─────────►│ • sequence_index: 4                           │
│   ont:charOffsetStart 140 ; ont:spanLength 95    │          │ • document_urn: "urn:archive:garf..."         │
└──────────────────────────────────────────────────┘          │ • is_deleted: false                           │
                                                              └───────────────────────────────────────────────┘
```

### 4.1. Consistency guarantees and the write pipeline (v1 and the v2 outlook)
* **v1 architecture (single-threaded Ingestion Worker):**
  1. Writes to the stores are performed sequentially by a dedicated worker that reads tasks from a local/asynchronous queue (Single Writer).
  2. The worker first registers and vectorises chunks in Weaviate (obtaining a UUIDv4) $\to$ then atomically writes the fact and quote RDF triples to Fuseki.
  3. The absence of parallel write transactions eliminates race conditions and Jena TDB2 locks. All operations are idempotent by ULID/UUID.
* **v2+ outlook (Transactional Outbox for a distributed environment):**
  * As load grows and the move to distributed workers is made, a **Transactional Outbox** scheme in PostgreSQL/Kafka is activated to coordinate distributed transactions (S3 $\to$ Weaviate $\to$ Fuseki $\to$ Kafka).

### 4.2. Quote-deduplication architecture (Split Quote Pattern)
* **Canonical quote (`CanonicalQuote`):** a single entity for identical or semantically close text. It is indexed in Weaviate `QuotesCollection` with a `FastEmbed / BGE-small` vector.
* **Quote occurrence (`QuoteOccurrence`):** the concrete location of the quote in a document (folio, line, page, offset).
* **Deduplication algorithm:**
  1. When a new fragment is extracted, the worker normalises the text and runs a vector search in `QuotesCollection` (cosine-similarity threshold $\text{score} \ge 0.95$).
  2. If a similar quote is found: only a new `QuoteOccurrence` is created, pointing at the existing `CanonicalQuote`.
  3. If there is no match: a new `CanonicalQuote`, a Weaviate `QuotesCollection` object and a linked `QuoteOccurrence` are created.

### 4.3. Chunking rules and strict offsets
* **Block identifiers:** generated as unique `UUIDv4 / ULID` values.
* **Immutability:** after a document is split, chunks are strictly immutable. Any repeated OCR or change of parsing strategy is registered as a new document version.
* **Strict order:** a document’s chunks have a contiguous `sequence_index` ($0, 1, 2, \dots, N$).
* **Quotes on chunk boundaries (Cross-chunk spans):** if a quote crosses a chunk boundary, `start_weaviate_block_id` points at the chunk where the quote **starts**, and `span_length` gives the full length of the quote string.

### 4.4. Direct semantic-link pattern (Dual Graph Pattern)
To support instant traversal of deep hierarchies (family trees, chains of land-survey succession, ADR succession in code) the system keeps a **dual record of semantic edges**:
1. **Direct edge:** created between subject and object (`ent:person_ivan ont:childOf ent:person_petr` or `ent:adr_auth_v2 ont:supersedes ent:adr_auth_v1`). This enables fast transitive SPARQL queries (Property Paths `+`, `*`).
2. **Fact node (`FactAssertion`):** holds the same `subject`, `predicate` and `object`, but is extended with audit fields, a verification status, confidence and links to `QuoteOccurrence` / `DocumentDescriptor`.
*Example:* A query for all ancestors, or for all superseded decisions, is executed in a single line via a Property Path (`?start ont:childOf+ ?ancestor`), and supporting quotes and archival folios are pulled in with an optional `OPTIONAL` join to `FactAssertion` when presenting the result to the user.

### 4.5. Two-sided RAG pipeline
1. **Text-first RAG:**
   * User query $\to$ Weaviate `BlocksCollection` (hybrid Dense + BM25 search with filter `is_deleted = false`) $\to$ `NVIDIA Rerank` (Top-K) $\to$ extract `start_weaviate_block_id` $\to$ look up related `QuoteOccurrence` $\to$ select `FactAssertion` from Fuseki.
2. **Graph-first RAG (GraphRAG):**
   * User query $\to$ Entity Linking $\to$ walk the subgraph in Fuseki (sub-graph traversal over `FactAssertion` or Dual Graph direct edges) $\to$ temporal filtering of facts $\to$ extract supporting quotes (`QuoteOccurrence` $\to$ `CanonicalQuote`) $\to$ pass verified facts with exact prooflinks to the LLM.

---

## 5. Document typology, locators and access-classification calculation

### 5.1. Summary table of identification standards:

| Document type | International standard | Identifier format (URN / URI) | Quote locators (where to find confirmation) |
|---|---|---|---|
| **Electronic / online** | RFC 3986 (URI) | `custodian:user@host/path`<br>`s3://bucket@host/path` | `char_offset_start`, `span_length`, `xpath`, `timestamp_sec` |
| **Archival file** | **ICA ISAD(G)** | `urn:archive:<archive_id>:<fonds>:<inv>:<file>`<br>*Example:* `urn:archive:garf.ru:f159:op749-1:d1544` | Folio (`folio: "127"`), side (`folio_side: "verso"` / verso), line (`line_number: 9`) |
| **Book / periodical** | **W3C BIBFRAME, ISBN** | `urn:isbn:978-5-17-118366-0`<br>`urn:library:<lib_id>:call:<call_number>` | Volume (`vol`), part (`part`), page (`page_number: 45`), paragraph (`para`) |
| **Museum object** | **ISO 21127 (CIDOC-CRM)** | `urn:museum:<museum_id>:inv:<inv_number>`<br>`urn:goskatalog.ru:item:<id>` | Inventory number (GIK/KP), stamp, side (obverse/reverse) |
| **Legal instrument** | **ELI, URN:LEX** | `urn:lex:ru:federal.law:2006-07-27:152-fz` | Section, chapter, article (`art: 12`), part (`part: 2`), clause (`clause: 1`) |
| **Scholarly article** | **DOI, CrossRef, arXiv** | `urn:doi:10.1038/s41586-020-2649-2`<br>`urn:arxiv:2305.18290` | Section (`sec: "3.2"`), page (`page`), table (`table`), equation (`eq`) |
| **Architecture decision / RFC (software)** | **MADR / RFC Style** | `urn:adr:<project>:<decision_id>`<br>`urn:rfc:<org>:<rfc_number>` | Heading (`heading: "Decision"`), status (`status: "Accepted"`), section (`sec: "Context"`) |
| **Source code / Git PR (software)** | **Git Commit / PR** | `urn:git:<repo_url>:commit:<commit_sha>`<br>`urn:github:<repo>/pull/<pr_id>` | File path (`file_path: "src/auth.py"`), line range (`lines: "45-62"`), commit hash |
| **Laboratory protocol / tasting** | **ISO/IEC 17025 / OIV** | `urn:lab:report:<lab_id>:<protocol_no>`<br>`urn:tasting:competition:<comp_id>:<year>` | Sample number (`sample: "K2-2016"`), protocol row (`row: 4`), page (`page`) |

### 5.2. Access policy and calculation of the resulting document classification
* **Internal perimeter:** all authorised researchers and workers have full read access to all knowledge-graph data.
* **Resulting classification (Security Classification Aggregation):**
  When a synthetic report, briefing or LLM answer is produced, the confidentiality level of the generated document is computed as the **maximum classification among all facts and quotes used**:
  $$\text{Resulting Access Policy} = \max_{i} (\text{Fact}_i.\text{access\_policy})$$
  *Hierarchy of access levels:*
  $$\text{Public (0)} < \text{Internal (1)} < \text{RestrictedByAgreement (2)} < \text{Confidential (3)}$$
* On the way out the system marks the finished document with the corresponding classification, and a human operator takes the final decision on publication or distribution.

---

## 6. Graph validation (W3C SHACL)

The shapes guarantee the integrity of facts, quotes, dates, fuzzy intervals and polymorphic document metadata in Apache Jena Fuseki:

```turtle
@prefix sh:      <http://www.w3.org/ns/shacl#> .
@prefix ont:     <http://kg.myproject.org/ontology/> .
@prefix schema:  <https://schema.org/> .
@prefix xsd:     <http://www.w3.org/2001/XMLSchema#> .
@prefix dcterms: <http://purl.org/dc/terms/> .

# 1. Validation of a fact-assertion entity (FactAssertion)
ont:FactAssertionShape a sh:NodeShape ;
    sh:targetClass ont:FactAssertion ;
    sh:property [
        sh:path ont:subject ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:nodeKind sh:IRI ;
        sh:message "A fact assertion must contain a canonical subject (IRI)." ;
    ] ;
    sh:property [
        sh:path ont:predicate ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:nodeKind sh:IRI ;
        sh:message "A fact assertion must contain a predicate (IRI)." ;
    ] ;
    sh:property [
        sh:path ont:object ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:message "A fact assertion must contain an object (IRI or Literal)." ;
    ] ;
    # Flexible calendar and historical time (optional)
    sh:property [
        sh:path ont:validFrom ;
        sh:minCount 0 ; sh:maxCount 1 ;
        sh:or (
            [ sh:datatype xsd:date ]
            [ sh:datatype xsd:gYear ]
            [ sh:datatype xsd:gYearMonth ]
            [ sh:datatype xsd:dateTime ]
            [ sh:datatype xsd:string ]
        ) ;
        sh:message "validFrom must be a valid time type (date, gYear, gYearMonth, dateTime or an EDTF string)." ;
    ] ;
    sh:property [
        sh:path ont:validTo ;
        sh:minCount 0 ; sh:maxCount 1 ;
        sh:or (
            [ sh:datatype xsd:date ]
            [ sh:datatype xsd:gYear ]
            [ sh:datatype xsd:gYearMonth ]
            [ sh:datatype xsd:dateTime ]
            [ sh:datatype xsd:string ]
        ) ;
        sh:message "validTo must be a valid time type (date, gYear, gYearMonth, dateTime or an EDTF string)." ;
    ] ;
    # Fuzzy historical bounds (Time-Span) and eras
    sh:property [
        sh:path ont:earliestBegin ;
        sh:minCount 0 ; sh:maxCount 1 ;
        sh:or ( [ sh:datatype xsd:date ] [ sh:datatype xsd:gYear ] [ sh:datatype xsd:string ] ) ;
        sh:message "earliestBegin must be a date or an interval string." ;
    ] ;
    sh:property [
        sh:path ont:latestEnd ;
        sh:minCount 0 ; sh:maxCount 1 ;
        sh:or ( [ sh:datatype xsd:date ] [ sh:datatype xsd:gYear ] [ sh:datatype xsd:string ] ) ;
        sh:message "latestEnd must be a date or an interval string." ;
    ] ;
    sh:property [
        sh:path ont:temporalContext ;
        sh:minCount 0 ; sh:maxCount 1 ;
        sh:nodeKind sh:IRI ;
        sh:message "temporalContext (era/period) must be a reference to an entity (IRI)." ;
    ] ;
    sh:property [
        sh:path ont:confidence ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:float ;
        sh:minInclusive 0.0 ; sh:maxInclusive 1.0 ;
        sh:message "Confidence must be a number from 0.0 to 1.0." ;
    ] ;
    sh:property [
        sh:path ont:status ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:in ( ont:Raw ont:Clean ont:Verified ont:Contradicted ont:Duplicate ont:Deprecated ) ;
        sh:message "Invalid ont:status value." ;
    ] ;
    sh:property [
        sh:path ont:origin ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:in ( ont:Automated ont:Archival ont:Bibliographic ont:Museum ont:ExternalLaw ont:Technical ont:Manual ) ;
        sh:message "Invalid ont:origin value." ;
    ] ;
    sh:property [
        sh:path ont:accessPolicy ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:in ( ont:Public ont:Internal ont:RestrictedByAgreement ont:Confidential ) ;
        sh:message "Invalid ont:accessPolicy value." ;
    ] ;
    # Safe date-consistency check (string comparison in ISO-8601/EDTF format)
    sh:sparql [
        sh:message "validFrom must be chronologically less than or equal to validTo." ;
        sh:prefixes [ sh:declare [ sh:prefix "ont" ; sh:namespace "http://kg.myproject.org/ontology/" ] ] ;
        sh:select """
            SELECT $this
            WHERE {
                $this ont:validFrom ?from ;
                      ont:validTo ?to .
                FILTER (STR(?from) > STR(?to))
            }
        """ ;
    ] .

# 2. Validation of a canonical quote
ont:CanonicalQuoteShape a sh:NodeShape ;
    sh:targetClass ont:CanonicalQuote ;
    sh:property [
        sh:path ont:canonicalText ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "A canonical quote must contain non-empty text." ;
    ] ;
    sh:property [
        sh:path ont:textSha256 ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "A canonical quote must contain a SHA-256 hash." ;
    ] .

# 3. Validation of a quote occurrence in a document
ont:QuoteOccurrenceShape a sh:NodeShape ;
    sh:targetClass ont:QuoteOccurrence ;
    sh:property [
        sh:path ont:hasCanonicalQuote ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:nodeKind sh:IRI ;
        sh:message "A quote occurrence must refer to ont:CanonicalQuote." ;
    ] ;
    sh:property [
        sh:path dcterms:source ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:nodeKind sh:IRI ;
        sh:message "A quote occurrence must point at a source document (dcterms:source)." ;
    ] .

# 4. Validation of a basic document descriptor (DocumentDescriptor)
ont:DocumentDescriptorShape a sh:NodeShape ;
    sh:targetClass ont:DocumentDescriptor ;
    sh:property [
        sh:path schema:name ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "A document must have a title (schema:name)." ;
    ] ;
    sh:property [
        sh:path ont:accessPolicy ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:in ( ont:Public ont:Internal ont:RestrictedByAgreement ont:Confidential ) ;
        sh:message "Invalid ont:accessPolicy classification." ;
    ] .

# 5. Validation of an archival file (ArchivalDocument)
ont:ArchivalDocumentShape a sh:NodeShape ;
    sh:targetClass ont:ArchivalDocument ;
    sh:property [
        sh:path schema:name ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "An archival document must have a title (schema:name)." ;
    ] ;
    sh:property [
        sh:path ont:fonds ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "Archival fonds (ont:fonds) is not set." ;
    ] ;
    sh:property [
        sh:path ont:inventory ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "Inventory (ont:inventory) is not set." ;
    ] ;
    sh:property [
        sh:path ont:fileUnit ;
        sh:minCount 1 ; sh:maxCount 1 ;
        sh:datatype xsd:string ;
        sh:message "File unit number (ont:fileUnit) is not set." ;
    ] .
```

---

## 7. Examples of ontological data (Turtle)

```turtle
@prefix rdf:         <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs:        <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd:         <http://www.w3.org/2001/XMLSchema#> .
@prefix schema:      <https://schema.org/> .
@prefix skos:        <http://www.w3.org/2004/02/skos/core#> .
@prefix prov:        <http://www.w3.org/ns/prov#> .
@prefix dcterms:     <http://purl.org/dc/terms/> .
@prefix ont:         <http://kg.myproject.org/ontology/> .
@prefix ent:         <http://kg.myproject.org/entity/> .
@prefix doc:         <http://kg.myproject.org/doc/> .
@prefix quote_canon: <http://kg.myproject.org/quote/canonical/> .
@prefix quote_occ:   <http://kg.myproject.org/quote/occurrence/> .
@prefix assertion:   <http://kg.myproject.org/assertion/> .
@prefix user:        <http://kg.myproject.org/user/> .

# ==============================================================================
# 1. ENTITY DIRECTORY
# ==============================================================================

ent:mid_ru a schema:GovernmentOrganization ;
    skos:prefLabel "Министерство иностранных дел"@ru ;
    skos:altLabel  "МИД Российской Империи", "МИД" .

ent:diplomatic_exam a schema:EducationalOccupationalCredential ;
    skos:prefLabel "Дипломатический экзамен"@ru .

user:historian_petrov a schema:Person, prov:Agent ;
    schema:name "Историк В. Петров" ;
    ont:role    "Архивный исследователь" .

# ==============================================================================
# 2. ARCHIVAL DOCUMENT WITH METADATA
# ==============================================================================

doc:garf_f159_op749_d1544 a ont:ArchivalDocument ;
    ont:canonicalUrn       "urn:archive:garf.ru:f159:op749-1:d1544" ;
    ont:archiveName        "Государственный архив Российской Федерации (ГА РФ)" ;
    ont:fonds              "Фонд 159" ;
    ont:inventory          "Опись 749/1" ;
    ont:fileUnit           "Дело 1544" ;
    schema:dateCreated     "1914"^^xsd:gYear ;
    schema:name            "Общие правила прохождения дипломатической службы в МИД" ;
    ont:accessPolicy       ont:Public ;
    dcterms:created        "2026-09-06T15:00:00Z"^^xsd:dateTime ;
    prov:wasAttributedTo   user:historian_petrov ;
    ont:version            1 ;
    ont:isDeleted          false .

# ==============================================================================
# 3. CANONICAL QUOTE AND ITS PHYSICAL OCCURRENCE IN THE FILE
# ==============================================================================

# Canonical text (one per system)
quote_canon:qc_01J7N4B2X a ont:CanonicalQuote ;
    ont:canonicalText      "Лица, поступающие на дипломатическую службу, обязаны выдержать дипломатический экзамен..." ;
    ont:textSha256         "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" ;
    dcterms:created        "2026-09-06T15:10:00Z"^^xsd:dateTime ;
    ont:isDeleted          false .

# Physical occurrence of the quote in the archival file
quote_occ:qocc_01J7OCC99 a ont:QuoteOccurrence ;
    ont:hasCanonicalQuote  quote_canon:qc_01J7N4B2X ;
    dcterms:source         doc:garf_f159_op749_d1544 ;
    ont:exactText          "Лица, поступающие на дипломатическую службу, обязаны выдержать дипломатический экзамен..." ;
    ont:folio              "127" ;
    ont:folioSide          "verso" ;
    ont:lineNumber         9 ;
    ont:startVectorBlockId "7c9e6679-7425-5f3e-a123-456789abcdef" ;
    ont:charOffsetStart    140 ;
    ont:spanLength         95 ;
    dcterms:created        "2026-09-06T15:10:00Z"^^xsd:dateTime ;
    prov:wasAttributedTo   user:historian_petrov ;
    ont:isDeleted          false .

# ==============================================================================
# 4. FACT ASSERTIONS (FactAssertion) AND DIRECT EDGES (Dual Graph)
# ==============================================================================

# 4.1. Pre-revolutionary period (1914–1917)
assertion:fact_01J7N4B2X8MZP a ont:FactAssertion ;
    ont:subject            ent:mid_ru ;
    ont:predicate          ont:requiresCredential ;
    ont:object             ent:diplomatic_exam ;
    ont:origin             ont:Archival ;
    ont:status             ont:Verified ;
    ont:confidence         "1.00"^^xsd:float ;
    ont:accessPolicy       ont:Public ;
    ont:validFrom          "1914-01-01"^^xsd:date ;
    ont:validTo            "1917-10-25"^^xsd:date ;
    ont:hasEvidenceQuote   quote_occ:qocc_01J7OCC99 ;
    dcterms:source         doc:garf_f159_op749_d1544 ;
    dcterms:created        "2026-09-06T15:30:00Z"^^xsd:dateTime ;
    prov:wasAttributedTo   user:historian_petrov ;
    ont:verifiedAt         "2026-09-06T16:00:00Z"^^xsd:dateTime ;
    ont:verifiedBy         user:historian_petrov ;
    ont:version            1 ;
    ont:isDeleted          false .

# 4.2. Soviet period (1922–1930) — a separate independent instance
assertion:fact_01J7SOV123456 a ont:FactAssertion ;
    ont:subject            ent:mid_ru ;
    ont:predicate          ont:requiresCredential ;
    ont:object             ent:diplomatic_exam ;
    ont:origin             ont:ExternalLaw ;
    ont:status             ont:Verified ;
    ont:confidence         "0.95"^^xsd:float ;
    ont:accessPolicy       ont:Internal ;
    ont:validFrom          "1922-03-15"^^xsd:date ;
    ont:validTo            "1930-01-01"^^xsd:date ;
    dcterms:source         doc:soviet_decree_1922 ;
    dcterms:created        "2026-09-06T15:35:00Z"^^xsd:dateTime ;
    prov:wasAttributedTo   user:historian_petrov ;
    ont:version            1 ;
    ont:isDeleted          false .

# ==============================================================================
# 5. EXAMPLES FROM OTHER DOMAINS (Genealogy, Land, Software/ADR)
# ==============================================================================

# --- Example A: Genealogy and fuzzy dates (14th century) ---
ent:person_dmitry a schema:Person ;
    schema:name "Князь Дмитрий" .

ent:person_ivan a schema:Person ;
    schema:name "Князь Иван" .

# Direct semantic edge for fast transitive queries (?x ont:childOf+ ?ancestor)
ent:person_ivan ont:childOf ent:person_dmitry .

# Fact node with a fuzzy historical interval (Time-Span)
assertion:fact_genealogy_01 a ont:FactAssertion ;
    ont:subject            ent:person_ivan ;
    ont:predicate          ont:childOf ;
    ont:object             ent:person_dmitry ;
    ont:origin             ont:Archival ;
    ont:status             ont:Verified ;
    ont:confidence         "0.90"^^xsd:float ;
    ont:accessPolicy       ont:Public ;
    ont:validFrom          "1350"^^xsd:gYear ;
    ont:earliestBegin      "1348"^^xsd:gYear ;
    ont:latestEnd          "1389"^^xsd:gYear ;
    ont:temporalContext    ent:middle_ages_ru ;
    dcterms:created        "2026-09-06T17:00:00Z"^^xsd:dateTime ;
    ont:version            1 ;
    ont:isDeleted          false .

# --- Example B: Software development and Architecture Decision Records (ADR) ---
ent:adr_auth_v2 a ont:DecisionRecord ;
    schema:name            "ADR-002: JWT Auth Migration" ;
    ont:decisionStatus     "Accepted" ;
    ont:decisionDate       "2026-03-01"^^xsd:date ;
    ont:supersedes         ent:adr_auth_v1 . # Direct succession edge

assertion:fact_adr_supersede a ont:FactAssertion ;
    ont:subject            ent:adr_auth_v2 ;
    ont:predicate          ont:supersedes ;
    ont:object             ent:adr_auth_v1 ;
    ont:origin             ont:Technical ;
    ont:status             ont:Verified ;
    ont:confidence         "1.00"^^xsd:float ;
    ont:accessPolicy       ont:Internal ;
    ont:validFrom          "2026-03-01"^^xsd:date ;
    dcterms:created        "2026-09-06T18:00:00Z"^^xsd:dateTime ;
    ont:version            1 ;
    ont:isDeleted          false .
```

---

## 8. Graph queries and output for an LLM

### 8.1. Temporal-filtering rules in SPARQL
The system supports facts with any combination of dates (exact `xsd:date` dates, `xsd:gYear` years, `xsd:dateTime` timestamps or EDTF strings):
1. **Both dates are set:** the fact is true in the interval `validFrom <= targetDate && validTo >= targetDate`.
2. **Only `validFrom`:** the fact arose on `validFrom` and remains in force indefinitely (`validFrom <= targetDate`).
3. **Only `validTo`:** the fact was in force until the given date (`validTo >= targetDate`).
4. **Fuzzy intervals:** filter by the bounds `earliestBegin <= targetDate && latestEnd >= targetDate`.
5. **No dates (Timeless):** the fact is timeless and is always returned.

**A universal, type-safe SPARQL condition:**
```sparql
FILTER(
    (!BOUND(?validFrom) || STR(?validFrom) <= STR(?targetDate)) &&
    (!BOUND(?validTo)   || STR(?validTo)   >= STR(?targetDate))
)
```

---

### 8.2. SPARQL query with isolated polymorphic blocks

```sparql
PREFIX ont:      <http://kg.myproject.org/ontology/>
PREFIX dcterms:  <http://purl.org/dc/terms/>
PREFIX schema:   <https://schema.org/>
PREFIX xsd:      <http://www.w3.org/2001/XMLSchema#>

SELECT ?assertion ?subject ?predicate ?object ?validFrom ?validTo ?confidence ?status ?accessPolicy
       ?quoteOccUri ?exactText ?folio ?folioSide ?lineNumber ?pageNumber ?blockId ?charStart ?spanLen
       ?canonicalText
       ?doc ?docTitle ?canonicalUrn
       ?archiveName ?fonds ?inventory ?fileUnit
       ?isbn ?callNumber
       ?lawNumber ?article
       ?repoUrl ?commitSha ?prId ?adrStatus ?sampleNo
WHERE {
    # 1. Lookup of an active fact assertion
    ?assertion a ont:FactAssertion ;
               ont:subject ?subject ;
               ont:predicate ?predicate ;
               ont:object ?object ;
               ont:confidence ?confidence ;
               ont:status ?status ;
               ont:accessPolicy ?accessPolicy ;
               ont:isDeleted false .

    OPTIONAL { ?assertion ont:validFrom ?validFrom . }
    OPTIONAL { ?assertion ont:validTo ?validTo . }

    # 2. Temporal filter for the date of interest (e.g. 1914-06-01)
    BIND("1914-06-01" AS ?targetDate)
    FILTER(
        (!BOUND(?validFrom) || STR(?validFrom) <= STR(?targetDate)) &&
        (!BOUND(?validTo)   || STR(?validTo)   >= STR(?targetDate))
    )

    # 3. Selection of evidence quotes and their locators
    OPTIONAL {
        ?assertion ont:hasEvidenceQuote ?quoteOccUri .
        ?quoteOccUri a ont:QuoteOccurrence ;
                     ont:isDeleted false .
        
        OPTIONAL { ?quoteOccUri ont:exactText ?exactText . }
        OPTIONAL { ?quoteOccUri ont:hasCanonicalQuote ?canQuote . ?canQuote ont:canonicalText ?canonicalText . }
        OPTIONAL { ?quoteOccUri ont:folio ?folio ; ont:folioSide ?folioSide ; ont:lineNumber ?lineNumber . }
        OPTIONAL { ?quoteOccUri ont:pageNumber ?pageNumber . }
        OPTIONAL { ?quoteOccUri ont:startVectorBlockId ?blockId ; ont:charOffsetStart ?charStart ; ont:spanLength ?spanLen . }
        
        # 4. Basic document metadata
        OPTIONAL {
            ?quoteOccUri dcterms:source ?doc .
            ?doc ont:isDeleted false .
            OPTIONAL { ?doc schema:name ?docTitle . }
            OPTIONAL { ?doc ont:canonicalUrn ?canonicalUrn . }
            
            # 5. Isolated polymorphic metadata blocks by document type
            # Archival file (ISAD(G))
            OPTIONAL {
                ?doc ont:archiveName ?archiveName ;
                     ont:fonds ?fonds ;
                     ont:inventory ?inventory ;
                     ont:fileUnit ?fileUnit .
            }
            # Printed book / article (BIBFRAME / ISBN)
            OPTIONAL {
                ?doc ont:isbn ?isbn .
                OPTIONAL { ?doc ont:callNumber ?callNumber . }
            }
            # Legal instrument (ELI)
            OPTIONAL {
                ?doc ont:lawNumber ?lawNumber .
                OPTIONAL { ?doc ont:article ?article . }
            }
            # Software artefact / ADR / Git (Software & Decisions)
            OPTIONAL {
                ?doc ont:repoUrl ?repoUrl ;
                     ont:commitSha ?commitSha .
                OPTIONAL { ?doc ont:prId ?prId . }
                OPTIONAL { ?doc ont:decisionStatus ?adrStatus . }
            }
            # Laboratory protocol / Tasting
            OPTIONAL {
                ?doc ont:sampleNumber ?sampleNo .
            }
        }
    }
}
```

---

### 8.3. Example of a fast transitive query over a hierarchy (Dual Graph Property Path)

A query for all ancestors of a person at any depth, with optional extraction of supporting facts:

```sparql
PREFIX ont:  <http://kg.myproject.org/ontology/>
PREFIX ent:  <http://kg.myproject.org/entity/>

SELECT ?ancestor ?assertion ?quoteText
WHERE {
    # 1. Instant transitive walk of the hierarchy via a Dual Graph direct edge
    ent:person_ivan ont:childOf+ ?ancestor .

    # 2. Optional pull of audit data and proofs for each hop
    OPTIONAL {
        ?assertion a ont:FactAssertion ;
                   ont:object ?ancestor ;
                   ont:predicate ont:childOf ;
                   ont:isDeleted false ;
                   ont:hasEvidenceQuote/ont:hasCanonicalQuote/ont:canonicalText ?quoteText .
    }
}
```

---

### 8.4. Final JSON API response for an LLM

```json
{
  "query": "Какие правила сдачи дипломатического экзамена действовали в МИД в 1914 году?",
  "target_date": "1914-06-01",
  "aggregate_access_policy": "Public",
  "facts": [
    {
      "assertion_id": "http://kg.myproject.org/assertion/fact_01J7N4B2X8MZP",
      "subject": "http://kg.myproject.org/entity/mid_ru",
      "predicate": "http://kg.myproject.org/ontology/requiresCredential",
      "object": "http://kg.myproject.org/entity/diplomatic_exam",
      "validity": {
        "valid_from": "1914-01-01",
        "valid_to": "1917-10-25"
      },
      "confidence": 1.0,
      "status": "Verified",
      "access_policy": "Public",
      "audit": {
        "created_at": "2026-09-06T15:30:00Z",
        "created_by": "user:historian_petrov",
        "verified_at": "2026-09-06T16:00:00Z",
        "verified_by": "user:historian_petrov",
        "version": 1
      },
      "evidence": [
        {
          "occurrence_id": "http://kg.myproject.org/quote/occurrence/qocc_01J7OCC99",
          "canonical_text": "Лица, поступающие на дипломатическую службу, обязаны выдержать дипломатический экзамен...",
          "exact_text": "Лица, поступающие на дипломатическую службу, обязаны выдержать дипломатический экзамен...",
          "locator": {
            "folio": "127",
            "side": "verso (об.)",
            "line": 9
          },
          "digital_reference": {
            "start_weaviate_block_id": "7c9e6679-7425-5f3e-a123-456789abcdef",
            "char_offset_start": 140,
            "span_length": 95
          },
          "document": {
            "canonical_urn": "urn:archive:garf.ru:f159:op749-1:d1544",
            "title": "Общие правила прохождения дипломатической службы в МИД",
            "doc_type": "Archival",
            "archive_name": "Государственный архив Российской Федерации (ГА РФ)",
            "fonds": "Фонд 159",
            "inventory": "Опись 749/1",
            "file_unit": "Дело 1544",
            "year": "1914"
          }
        }
      ]
    }
  ]
}
```

---

## 9. Resulting technology stack and debt management

### Practical technology stack (v1):

* **Knowledge and fact core:** **Apache Jena Fuseki** (TDB2, SPARQL 1.1 Endpoint, `FactAssertion` model + `Dual Graph` direct edges).
* **Schema validation of the graph:** **W3C SHACL** (Shapes Constraint Language with support for fuzzy intervals and polymorphic documents).
* **Vector engine and RAG search:** **Weaviate 1.25+**:
  * `QuotesCollection`: quote deduplication with a local model (`FastEmbed / BGE-small`) and filter `is_deleted = false`.
  * `BlocksCollection`: hybrid chunk search (OpenAI `text-embedding-3-large` + BM25) + `NVIDIA Rerank` reranking (Cross-Encoder) with filter `is_deleted = false`.
* **Document originals:** filesystem / MinIO / Git / S3 (access by stable URI/URN).
* **Write pipeline and state management:** a Python Ingestion Worker (reads from an asynchronous queue / FIFO of tasks, writes sequentially to Weaviate and Fuseki without transaction races).
* **Service API:** FastAPI + Pydantic v2 (polymorphic validation schemas).

---

### Architectural debt and scalability (Technical Debt & Roadmap):

1. **Write model in Jena Fuseki (TDB2 Single Writer):**
   * *Current state (v1):* a single-threaded queue worker avoids Jena TDB2 locks.
   * *Scaling plan (v2+):* when moving to a distributed multi-threaded environment — attach a Transactional Outbox (PostgreSQL / Kafka) or migrate to a distributed RDF cluster (**Ontotext GraphDB Cluster** / **AWS Neptune**).
2. **Temporality and As-Of queries:**
   * *Current state (v1):* validation and filtering by historical intervals (`validFrom`/`validTo`, `earliestBegin`/`latestEnd`) is done with native SPARQL 1.1 filters directly in Fuseki.
   * *Scaling plan (v2+):* move granular graph-state snapshots into a dedicated Time-Travel Audit Store if second-by-second audit of billions of events is required.
