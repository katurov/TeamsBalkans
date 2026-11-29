# Method for remediating missing entities in Weaviate

This document records the procedure and technical algorithm for closing gaps between the knowledge graph (Apache Jena Fuseki) and the vector database (Weaviate).

---

## 1. Diagnosis and composition of the gaps

A synchronisation audit found **164 unique entities** in the graph that were missing from Weaviate:
1. **159 talks and sessions (`ont:Talk`)**:
   - 95 talks from the Solana Summit / BlockSplit conferences (typed as `ont:Talk` + `schema:CreativeWork`).
   - 64 talks and sessions extracted from announcements (`doc/email_*`).
   - *Why they were skipped:* the historical script `ingest_and_vectorize.py` filtered strictly on `?s a schema:Event`.
2. **5 locations (`schema:Place`)**:
   - 3 venues and regions for SaaStanak 2026:
     - `loc_croatia` (Croatia)
     - `loc_sibenik` (Šibenik)
     - `loc_amadria_park_hotel_ivan` (Amadria Park Hotel Ivan, the main venue)
     - *Why they were skipped:* the script `ingest_saastanak.py` handled only `Person` and `Organization`.
   - 2 aliases of Startit Belgrade (`loc_startit_beograd`, `loc_google_maps_6cvn`), linked with `owl:sameAs` to the canonical `loc_startit_center_belgrade`.

---

## 2. Step-by-step remediation algorithm

### Step 1: Enrich location aliases in Weaviate
For objects that have `owl:sameAs`:
1. Find the canonical venue object in Weaviate (`loc_startit_center_belgrade`, UUID `9342f58c-2bf4-5dc0-9b7c-e87f211de539`).
2. Append these strings to the `synonyms` array:
   - `"Startit Beograd"`
   - `"Google Maps Location (Startit Belgrade)"`
3. Call `PUT /v1/objects/{uuid}` to save the updated synonym list.

---

### Step 2: Vectorise the missing venues (`schema:Place` $\rightarrow$ `PB_Entity`)
For the 3 SaaStanak locations (`loc_croatia`, `loc_sibenik`, `loc_amadria_park_hotel_ivan`):
1. SPARQL-select all names (`schema:name`, `rdfs:label`), addresses (`schema:address`), parent locations (`schema:containedInPlace`) and descriptions (`schema:description`).
2. Store every language variant (EN, HR, SR, RU) in the `synonyms` array.
3. Build `embed_text`: `f"Location: {name}. In {parent}. Address: {address}. {description}"`.
4. Generate a deterministic `UUIDv5`: `uuid5(NAMESPACE_URL, place_uri)`.
5. Obtain an embedding from Ollama `bge-m3:latest`.
6. Load into class `PB_Entity` (property `category`: `"Place"`, `fuseki_uri`: `place_uri`).

---

### Step 3: Vectorise talks and sessions (`ont:Talk` $\rightarrow$ `PB_EventText`)
For the 159 talks:
1. Run a SPARQL query that aggregates speakers and parent events:
   ```sparql
   PREFIX ont: <https://teamsbalkans.teamof.top/ontology/>
   PREFIX schema: <https://schema.org/>

   SELECT ?talk ?title ?desc ?startDate ?locName ?parentEvent ?parentUri
          (GROUP_CONCAT(DISTINCT ?perfName; separator=", ") AS ?speakers)
   WHERE {
     ?talk a ont:Talk ;
           schema:name ?title .
     OPTIONAL { ?talk schema:description ?desc }
     OPTIONAL { ?talk schema:startDate ?startDate }
     OPTIONAL { ?talk schema:location/schema:name ?locName }
     OPTIONAL { ?talk schema:isPartOf ?parentUri . ?parentUri schema:name ?parentEvent }
     OPTIONAL { ?talk schema:performer/schema:name ?perfName }
   }
   GROUP BY ?talk ?title ?desc ?startDate ?locName ?parentEvent ?parentUri
   ```
2. Synthesise structured context for the vector:
   ```python
   text_chunk = f"[{parentEvent or 'Conference'}] {title}. Speakers: {speakers}. Location: {locName}. {desc}"
   ```
3. Build a `PB_EventText` object:
   - `id`: `str(uuid.uuid5(uuid.NAMESPACE_URL, talk_uri))`
   - `class`: `"PB_EventText"`
   - `properties`:
     - `fuseki_uri`: `talk_uri`
     - `talk_uri`: `talk_uri`
     - `event_uri`: `parentUri` if present, otherwise `talk_uri`
     - `title`: `title`
     - `text_chunk`: `text_chunk`
     - `event_type`: `"Talk"`
     - `date`: `startDate` (if set)
     - `location_name`: `locName`
     - `metadata_json`: JSON with speakers, venue and parent event
4. Generate embeddings in batches of 20 via Ollama (`bge-m3:latest`).
5. Write to Weaviate in batches of 50 (`POST /v1/batch/objects`).

---

## 3. Success criteria (post-remediation verification)

After the method is applied, the system must meet these metrics:
1. **Weaviate object counts:**
   - `PB_Entity`: grows from 866 to **869** (+3 locations).
   - `PB_EventText`: grows from 485 to **644** (+159 talks).
   - Total Weaviate objects: **3,244** (previously 3,082).
2. **Entity coverage:**
   - `schema:Place` in Weaviate: **100%** (126 of 126, counting alias synonyms).
   - `ont:Talk` in Weaviate: **100%** (409 of 409).
3. **Referential integrity:**
   - 100% of `fuseki_uri` values on the new objects resolve in Fuseki without errors.
   - 0 dangling or incorrect links.
