# Specification: improvements to the PeopleBalkans MCP server (v1.30.0 → 1.31)

> Historical specification written for the previous MCP server; the current server (`mcp/`) implements it and requires authentication.

**Context.** The previous MCP (`https://teamsbalkans.teamof.top/mcp`, streamable HTTP, no authentication at the time) gives agents access to the Fuseki graph `/PeopleBalkans` and the Weaviate vector index (classes `PB_Entity`, `PB_EventText`, `PB_DocumentBlock`, `PB_CanonicalQuote`). An audit on 22 November 2026 (see `audit_report.md`) found personal-data leaks through all five tools, incomplete dossiers and useless quote search.
**Priorities:** P0 — before the next public use, P1 — in this release, P2 — if possible.

---

## 1. Filtering personal data on the output (P0)

### 1.1. Problem
Cleaning the data (`fixes_safe.rq`) is not enough: any new import of email will bring PII back in. Leaks currently go through:
- `search` → `PB_EventText` snippets (`event_ue_89`, `event_ue_38`) containing a phone number, an email and “On … wrote:”;
- `get_dossier` / `get_speech_text` → the same text;
- `query_sparql` / `get_resource_rdf` → 161 email bodies, 164 senders, `schema:email` on people, `schema:recipient` → `person_pavel_katurov`.

### 1.2. Requirements
1. A single `redact(text) -> text` module is applied to **every** string returned by **any** tool: snippets, titles, dossier Markdown, `get_speech_text` texts, values in `query_sparql` (compact and raw) and literals in the Turtle from `get_resource_rdf`.
2. What to mask:
   - email → `[email скрыт]`. Exception: an explicit allowlist of public organisation addresses, set in the config;
   - phone numbers: `+381…`, `06x…`, international `+N …` → `[телефон скрыт]`;
   - correspondence tails from the line `On … wrote:` / `-----Original Message` / `Forwarded message` / `Пересылаемое сообщение` to the end → `[цитируемая переписка удалена]`;
   - signature blocks after `———` / `-- ` if they contain a phone number or an email;
   - Google Meet codes, PINs, `zoom.us/…` links, `t.me/+…` / `joinchat` invites, URL parameters `tk|token|uuid|pwd|key|sig|auth|access_token`;
   - EMBG (13 digits with a valid checksum), IBAN, Serbian account numbers `ddd-d{6,13}-dd`.
   - Public profiles (`linkedin.com/in/…`, `github.com/…`, `x.com/…`, websites) are **not** masked.
3. Honour `pb:accessPolicy`. Resources whose policy is not `pb:Public` are not served by the MCP at all: not in SPARQL (via query rewriting or a separate public dataset / named graph), not in RDF, not in search. The config lists classes and predicates that never go outside: by default `schema:EmailMessage`, `schema:articleBody`, `schema:sender`, `schema:recipient`, `schema:email`.
4. Recommended SPARQL approach: the MCP does not talk to `/PeopleBalkans`, but to a separate read-only dataset `/PeopleBalkansPublic`, built from the main dataset with a CONSTRUCT that filters on `accessPolicy` and a predicate stop-list, and runs `redact` over literals. Protection then does not depend on parsing the user’s SPARQL.
5. Log every redaction hit (tool, resource IRI, PII type, **without** the value itself) so dirty source data can be found.

### 1.3. Acceptance criteria
- `search(query, type="all", limit=50)` for the queries `wrote:`, `@gmail.com`, the owner’s full gmail address, `+381`, `Suosnivač generalni menadžer`, `tyvm`, `t.me`, `PIN`, `zoom` contains no match of the email, phone or “wrote:” regular expressions. There is an automated test.
- `query_sparql("SELECT ?b WHERE {?s <https://schema.org/articleBody> ?b}")` returns 0 rows.
- `query_sparql("SELECT ?e WHERE {?s <https://schema.org/email> ?e}")` returns 0 rows or only the allowlist.
- `get_resource_rdf("doc/email_166")` returns 404 (the resource is not public).
- `get_dossier("event_ue_89")` contains no phone number, email or “wrote:”.
- A regression test runs 200 random entities through `get_dossier` and `get_resource_rdf` and checks for PII with the regular expressions from `audit/pii.py`.

---

## 2. Dossier `get_dossier`: relations (P1)

### 2.1. Problem
- Only **outgoing** relations are shown. `person_pavel_katurov` has 82 incoming ones, including 8 talks and events via `schema:performer`, hackathon participation via `pb:hasParticipant`, videos via `schema:author`, a course via `schema:contributor`. None of this is shown. Even the outgoing `schema:performerIn` (3 items) is missing.
- For `loc_startit_novi_sad` the 50 events (`schema:location`) are not visible; for `org_startit`, 145 incoming links.
- Link targets are printed as bare IRIs (`pbe:talk_…`) without titles or dates.
- Technical fields (`pb:uuid`, `schema:identifier`) are mixed in with meaningful relations.
- Names are glued together with repeats (“Startit AI Hub Novi Sad / Startit Centar Novi Sad / … / Startit AI Hub Novi Sad”); the address is repeated three times.
- `owl:sameAs` between internal entities (Startit Belgrade: 3 IRIs) is not taken into account.

### 2.2. Requirements
1. Collect both outgoing and incoming relations in a single query (`{<e> ?p ?o} UNION {?s ?p <e>}`) and normalise them with a role dictionary:
   - **Talks:** `pb:speakerAt`, `schema:performerIn`, and incoming `schema:performer`, `pb:speaker`, `pb:hasSpeaker`, `pb:moderator`;
   - **Participation:** `pb:participantIn`, incoming `pb:hasParticipant`, `schema:attendee`;
   - **Organising / hosting / judging / mentoring:** `schema:organizer`, `pb:organizerOf`, `pb:hostOf`/`hasHost`, `pb:judgeOf`/`hasJudge`, `pb:mentorOf`/`hasMentor`;
   - **Works:** `pb:creatorOf`, incoming `schema:creator`/`schema:author`/`schema:contributor`;
   - **Place:** for places — incoming `schema:location` (events held here);
   - **Organisations:** incoming `schema:worksFor` (employees), `schema:sponsor`/`pb:sponsorOf`, `schema:funder`.
   A relation that arrives via several synonymous predicates is shown once.
2. Each relation is printed as a line “date — title (type) — `id`”, sorted by date descending. Titles and dates are fetched in one batch query.
3. An “Events and talks” block is mandatory for Person, Organization and Place, as promised by the tool description and the skill.
4. Merge `owl:sameAs` inside `https://teamsbalkans.teamof.top/entity/`: the dossier unites the relations of all aliases and lists them as “Also known as: …”.
5. Deduplicate names and attributes: one name per language, the rest under “Also: …” with no repeats.
6. Technical fields (`pb:uuid`, `schema:identifier`, `pb:version`, `pb:isDeleted`, `pb:accessPolicy`, `dct:created`, `prov:*`) are hidden by default. Add a parameter `include_technical: bool = false`.
7. Limit per relation group: 50, with a note “and N more, see query_sparql”.
8. `entity_id` accepts `person_x`, `entity:person_x`, `pbe:person_x` and a full IRI. The value is validated with the regex `^[A-Za-z0-9_\-.]+$` after normalisation and is passed into the query **only** as an escaped IRI or via `VALUES`. String interpolation is forbidden: today `entity_id = "x> ?p ?o } ; DROP ALL ; …"` reaches SPARQL and is stopped only by the write filter.
9. For a missing entity the response is a `not_found` error with the 3 nearest candidates from `search(type=entity)`.

### 2.3. Acceptance criteria
- `get_dossier("person_pavel_katurov")` has a “Talks” section with ≥ 8 entries: 4 NS Tech Talks talks, Xecut 09.03.2025, Xecut 05.07.2025, Data Sanity 16.08.2025 (talk and fireside), with titles and dates. There is a “Participation” section with Money Agent Hackathon Round 2 and Round 5.
- `get_dossier("loc_startit_novi_sad")` has an “Events here” section (50 events, the first 50 by date).
- `get_dossier("https://teamsbalkans.teamof.top/entity/person_pavel_katurov")` and `get_dossier("pbe:person_pavel_katurov")` return the same thing.
- `get_dossier("x> ?p ?o } ; DROP ALL ; SELECT * {<a")` returns `invalid_argument`, not a 403 from the SPARQL filter.
- The dossier has no `pb:uuid` or `schema:identifier` rows, and no repeated names or addresses.

---

## 3. Type display (P2)
**Problem:** “Type: Person, Person”, “Place, Place”. Local names `schema:Person` and `pb:Person` are printed without prefixes.
**Requirement:** print types as CURIEs with semantic deduplication: `schema:Person` (primary) and `pb:Person` only when `include_technical` is set. Order: the primary schema type, then specialisations (`pb:Talk`, `schema:Hackathon`).
**Acceptance:** for `person_pavel_katurov` the Type line has a single value `Person`; for `talk_2025_08_16_katurov`, `Talk (Event)`.

---

## 4. Prefixes and serialisation (P2)
**Problem:** `get_resource_rdf` and the dossier use synonymous prefixes: `ns1:`/`ont:`/`pb:` for the ontology and `ent:`/`entity:`/`pbe:`/`pb_ent:` for entities. Every response starts with 22 PREFIX lines.
**Requirements:**
1. One canonical prefix per namespace: `pb:` → `/ontology/`, `pbe:` → `/entity/`, `pbd:` → `/doc/`, `pbq:` → `/quote/`, `pba:` → `/assertion/`. Remove surplus prefix mappings in the Fuseki config and in the serialiser code.
2. In Turtle, emit only the prefixes that are actually used.
3. In `query_sparql` with `compact=true`, shorten both predicates and objects (today predicates are returned as full IRIs) using the same canonical prefixes.
**Acceptance:** the response of `get_resource_rdf("entity/person_pavel_katurov")` contains no `ns1:`, `ont:`, `ent:`, `entity:`, `pb_ent:`; PREFIX lines ≤ 6.

---

## 5. Quote index: rebuild (P1)

### 5.1. Problem
- 266 of 293 `pb:CanonicalQuote` nodes are in fact evidence spans for `FactAssertion` (jobTitle 47, worksFor 56, startDate 53, speakerAt 61, location 33, organizer 29…). 155 of them are fragments such as “Product Manager”, “novosadskom AI Hubu”, “builder”, “suosnivač”, “Startit NS”.
- 266 quotes have no `schema:creator`. In `search`, every quote is titled “Canonical Quote”, with no author, talk or date.
- `search("Sycophancy", type="quote")` → 0, even though the phrase is in the AI in Assessment transcript. `search("AI", type="quote")` → fragments with score ≈1.4.

### 5.2. Requirements
1. Split the classes: `pb:EvidenceSpan` for fact-evidence fragments, which are **not indexed** in `PB_CanonicalQuote`, and `pb:CanonicalQuote` only for utterances with a known author (`schema:creator` → Person) and a source (a transcript or a document).
2. Minimum requirements for a quote in the index: ≥ 8 words **or** ≥ 50 characters, an author is present, `dct:source` is present, and the text does not equal the `schema:name`/`alternateName` of any entity.
3. Rebuild `PB_CanonicalQuote` from `PB_DocumentBlock` transcripts: extract speaker turns and keep substantive utterances (LLM extraction with a check that `exactText` occurs in the block at `charOffsetStart`).
4. Output object for `type=quote`: `title` = “Author — Talk (date)”, `snippet` = the quote, plus `speaker_id`, `source_uri`, `block_uuid`.
**Acceptance:** the index contains no quotes shorter than 8 words. `search("AI", type="quote", limit=10)` returns only utterances with an author. `search("Sycophancy", type="quote")` finds the quote from de Vries’s talk (07.10.2026). No `title` equals “Canonical Quote”.

---

## 6. Snippet and search hygiene (P1)
1. **Double dates:** 79 of 1,111 inspected snippets start with “[2025-08-16] [2025-08-16] …”. Add the date prefix only once; if the text already starts with `[YYYY-MM-DD]`, do not add it.
2. **Template tails** such as “…Event venue and community meetup space in Balkans tech ecosystem.”, “Technical talk and presentation in Balkans tech”, “Role: X. Affiliated with: Y” must not appear in indexed text or in the snippet. If there is no description, the snippet is built from facts (date, place, speakers), without placeholders.
3. Snippets built from `schema:description` go through `redact()` (section 1) **both at index time and at serve time**.
4. **Event descriptions taken from email** (102 `event_ue_*` events, description = the first 300 characters of an email “Hey all, …”) must not be indexed as-is; they should be regenerated (see section 9).
5. **Parameter validation:**
   - `type ∈ {all, entity, event, quote, block}`, otherwise an `invalid_argument` error with the list of allowed values. Today `type="bogus"` silently returns emptiness.
   - `1 ≤ limit ≤ 50` with clipping. Today `limit=1000` returns 363 KB.
   - An empty `query` → error.
6. **Response format:** a single JSON object `{"results":[…], "total": N, "type": …}` instead of concatenated objects. For each result: `id` (short, usable with `get_dossier`), `uuid`, `class`, `title`, `snippet` (≤ 300 characters), `score`, `uri`.
7. **Ranking** (control queries, checked on 22.11):
   - «Павел Катуров» (entity) → the intended person is in 2nd place, after “Pavel Savchenko”. Requirement: an exact match of `name`/`alternateName` (accounting for Cyrillic and Latin) is always in 1st place.
   - “Startit Novi Sad” → `loc_startit_novi_sad` is in 2nd place, after “Science and Technology Park Novi Sad”. Requirement: the same.
   - “Xecut reverse engineering” (event) → the intended event of 09.03.2025 is only in 5th place.
   **Acceptance:** a set of ≥ 30 gold queries (`eval/queries.yaml`, expected id), metric MRR@10 ≥ 0.9, Recall@5 ≥ 0.95. Run in CI.

---

## 7. `query_sparql`: safety and correctness (P0/P1)
1. **P0.** Block writes by parsing the query (Jena `QueryFactory.create`, rdflib `prepareQuery` or equivalent), not by a substring check: only `SELECT`/`ASK`/`CONSTRUCT`/`DESCRIBE` are allowed; any `UpdateRequest` is rejected. Today legitimate queries with `"delete"` in a literal or with `?insert` as a variable name get 403.
2. **P0.** Forbid `SERVICE` (federated queries). `SERVICE <http://example.com/sparql>` reached a remote host: this is SSRF, including into the internal network (Fuseki 3030, Weaviate). Also forbid `LOAD`/`FROM <url>` with external URLs.
3. **P0.** Fuseki itself: the `/update` and `/data` endpoints of the `/PeopleBalkans` dataset are open on the local network with no password. Close them (`shiro.ini` or `fuseki:serviceUpdate` only on localhost) and point the MCP at a read-only service.
4. **P1.** Limits: a forced `LIMIT 1000` (if the query has a larger one, or no LIMIT), a 10 s timeout, response size ≤ 1 MB with a `truncated: true` flag. Today `SELECT * {?s ?p ?o}` returns the whole graph (5.7 MB).
5. **P1.** Fix `CONSTRUCT` and `DESCRIBE` (today “Expecting value: line 1 column 1”: Turtle is parsed as JSON) — return Turtle. `ASK` returns `{"boolean": true|false}`, not an empty string.
6. **P1.** Return Fuseki errors in a structured form (`invalid_query` + line and column), without internal details.
**Acceptance:** `SELECT ?s WHERE {?s schema:name ?n FILTER(CONTAINS(LCASE(?n),"delete"))}` runs. `INSERT DATA{…}`, `DELETE WHERE{…}`, `LOAD <…>`, `SELECT …; INSERT …` get `forbidden`. `SERVICE <…>` gets `forbidden`. `SELECT * {?s ?p ?o}` returns ≤ 1000 rows and `truncated:true`. `CONSTRUCT … LIMIT 2` returns Turtle. `ASK {?s ?p ?o}` returns `true`.

---

## 8. Other tools (P1)
- **`get_speech_text`:** for a non-UUID return `invalid_argument`, not “422: Weaviate HTTP error”. For a missing UUID return `not_found`, without exposing the backend. Output goes through `redact()`.
- **`get_resource_rdf`:**
  - accept `entity/x`, `/entity/x`, a full IRI and a CURIE;
  - a path outside the allowed prefixes (`entity/`, `doc/`, `quote/`, `assertion/`, `ontology/`) or containing `..` → `invalid_argument`;
  - a missing resource → `not_found`. Today `entity/nope_xyz`, `person_pavel_katurov` without a prefix, a full IRI and `../../etc/passwd` return 200 with empty Turtle that is only prefixes;
  - non-public resources → `not_found` (section 1.2.3).

---

## 9. Tool schemas (P1)
**Problem:** properties in `inputSchema` have no `description`, and `type` has no `enum`. Allowed values exist only in the docstring. The `search` docstring mentions type `event`, which is missing from the skill description. `query_sparql` has no `outputSchema`.
**Requirements:**
1. Every parameter has a `description` with an example.
2. `search.type`: `{"type":"string","enum":["all","entity","event","quote","block"],"default":"all"}`. `search.limit`: `{"type":"integer","minimum":1,"maximum":50,"default":5}`. `search.query`: `minLength: 1`.
3. `get_dossier.entity_id`: a `pattern` and a description of accepted forms. `get_speech_text.uuid`: `format: uuid`.
4. Description of each tool: 1–2 sentences on “when to use it” and a link to the other tools (`search` → `get_dossier` / `get_speech_text`).
5. Synchronise the user-facing skill description with the actual tools (add `event`).
**Acceptance:** `tools/list` passes a JSON Schema validator; every property has a `description`; a call to `search(type="bogus")` is rejected by the MCP client at validation time.

---

## 10. Weaviate reindexing (tied to a planned model change)
The owner plans to fully regenerate Weaviate (the same host as Fuseki) with a new embedding, ranking and reranking model. Rebuild requirements in light of the audit:
1. The source of the index is the graph **after** `fixes_safe.rq` and the decisions in `review.csv`. The index must not include `schema:EmailMessage`, `articleBody`, `sender`, `recipient`, `schema:email`, or resources with `accessPolicy ≠ pb:Public`.
2. Every text goes through `redact()` before vectorisation. The vector must not “remember” PII that is later hidden only on the way out.
3. Classes and objects: `PB_Entity` (from the dossier, with the normalised relations from section 2), `PB_EventText` (without template tails and double dates, section 6), `PB_DocumentBlock` (transcripts, chunks by speaker turn with metadata `speaker_id`, `talk_id`, `t_start`), `PB_CanonicalQuote` (only real quotes, section 5).
4. The new embedding model must be multilingual (ru, sr-Latn, sr-Cyrl, en). Hybrid search (BM25 + vector) with a reranker. An exact name match is boosted by a rule before the reranker.
5. Deterministic object UUIDs (uuid5 of the IRI and the chunk number), so that `get_speech_text` and agent links do not break on reindexing.
6. Before switching over, run the eval set from section 6.7 and the PII tests from section 1.3 against the new index. Keep the old index until acceptance.

---

## 11. Overall release readiness criteria
- All automated tests from sections 1.3, 2.3, 5.2, 6.7, 7 and 9 are green in CI.
- Manual check: Pavel Katurov’s dossier, `loc_startit_novi_sad`, `event_ue_89`, and search for “wrote:” / “+381” with no PII.
- The CHANGELOG describes the response-format changes (`search` → a JSON object, errors with codes), and the skill is updated to match.

## Entity slug/id generator (Cyrillic and diacritics)

Incident: 18 people with Cyrillic names (DTN, Grok Bot Serbia Hackathon 2026) were merged into a single node `entity/person_`, because the id generator drops all non-ASCII characters. Requirements:

1. **Transliteration before normalisation.** Russian Cyrillic is converted with a simple transliteration (`ж→zh, х→kh, ц→ts, ч→ch, ш→sh, щ→shch, ю→yu, я→ya, й→y, ь/ъ→∅`, as in `fixes_split_person.rq`). Serbian Cyrillic is converted to Serbian Latin (`ђ→dj, ј→j, љ→lj, њ→nj, ћ→c, џ→dz`). Latin diacritics are reduced to ASCII (`č/ć→c, š→s, ž→z, đ→dj`, then NFKD with combining marks stripped). Only after that, `[^a-z0-9]+ → _`.
2. **An empty slug is an error.** If nothing remains after the prefix (`person_`, `org_`, …), the import fails with an error and the name of the original record. The entity must not be written.
3. **A collision is an error.** If the generated id already exists with a different `schema:name` (after normalisation), the import stops and reports both sources. Automatic merging is not done. For namesakes an explicit suffix (`_2`) or a manual decision is required.
4. **Output guard.** A CI/import check: a `schema:Person` has no more than one `schema:name` per language. A signal of a collapsed merge is a node with several names or jobTitles.
5. **uuid** remains `uuid5(NAMESPACE_URL, full IRI)` and is computed from the final IRI.
