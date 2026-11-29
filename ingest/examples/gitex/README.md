# GITEX AI Belgrade 2027 graph patch (NOT applied)

> Worked example of a graph patch (already applied on 29 November 2026: 44 445 → 44 995 triples). Kept as a template. Current production procedure, including the Oracle Weaviate rebuild, is in `UPDATE_PROCEDURE.md`.


Prepared 29 November 2026. **Do not apply to Fuseki until the user explicitly agrees.**

## Files

- `gitex_patch.rq` — SPARQL UPDATE (`DELETE DATA` then `INSERT DATA`)
- `gitex_expected_counts.txt` — triple counts from a dry run on `~/pb_dump/after16.nt`
- `generate_gitex_patch.py` — generator (re-run if you need to rebuild the files)
- this README

## What the patch does

Keeps the existing event IRI `event_2027_05_gitex_ai_serbia`.

**Fixes**

- Official name becomes `GITEX AI Belgrade 2027`@en; `GITEX AI Serbia 2027` moves to `schema:alternateName`.
- `schema:startDate` 2027-05-24 → **2027-05-25** (`xsd:date`, same as the existing end date 2027-05-27).
- Venue moves from `loc_expo_2027_complex_belgrade` to a new place `loc_beogradski_sajam` (Belgrade Fair / Beogradski sajam). EXPO remains `schema:superEvent`.
- `loc_beogradski_sajam_hala_5` is now `schema:containedInPlace` the fair complex (the previous direct link to `loc_belgrade` is removed; the complex itself is in Belgrade). Address on the complex reuses the Fair address already on Hall 5: Bulevar vojvode Mišića 14.
- PKS stays `schema:partner`. It is **not** given `pb:hasHost`, because in this graph that property is used only for people who host or emcee events. The event description now states that PKS is the host.
- Organiser: existing `org_gitex_global` is kept; **inD Events FZE** is added as a second `schema:organizer`.
- Event URL: https://www.gitexbelgrade.com/
- Peter Brady: job title `Associate Vice President, Exhibitions`@en, `schema:worksFor` inD (the previous worksFor GITEX Global triple is removed). Description updated.
- Air Serbia remains `schema:sponsor` and `schema:partner`; its description now says GITEX AI Belgrade 2027.

**Keywords / topics:** not added. `schema:about` on events in this graph points to existing `topic_*` nodes, which we did not create.

**New programmes (sub-events)**

- `event_2027_05_gitex_see_100` — SEE 100 (deadline, eligibility including Moldova, PKS fee support, workshops, Supernova, partners).
- `event_2027_05_gitex_see_fintech` — SEE Fintech – Powered by AikBank, nested under SEE 100.
- `event_2027_05_gitex_romania_pavilion` — thin national-pavilion node, organisers ARIES and ARICE.

**Roles**

- Partners (`schema:partner`): PKS and Air Serbia (existing), plus SEE UP, Polish Chamber of Digital Economy, AikBank.
- Exhibitors: recorded as `schema:attendee` (BHAG DIGITAL, BLADE, Algotech, INTEGRA CITY). There is no exhibitor predicate in the current graph.
- Media partners: `pb:hasCommunityPartner` / `pb:communityPartnerOf` (Netokracija, Startup Cafe, Startup Club Skopje, The Recursive).
- Air Serbia airline/sponsor triples are unchanged.

**BLADE / VIAI**

- `product_blade_asi` is a `schema:Product` and `schema:Brand`, official name **BLADE ASI (Autonomous Security Intelligence)**, URL https://theblade.ai/.
- `org_viai_doo_beograd` is the legal entity (PIB 114392640, MB 22016920 in the description, founded 2024-05-30, Mike Alasa 5A). `schema:brand` → BLADE; BLADE `schema:manufacturer` → VIAI.
- VIAI `schema:sameAs` https://www.linkedin.com/company/viai-d-o-o/ (footer of theblade.ai: “BLADE ASI - VIAI Product”).
- Owners, director and financials of VIAI are **not** imported.

**People and organisations** — see the counts file and the INSERT block. Edvardas Šileris, Arnaud Wiehe and Renato Grgurić are added with job titles and employers only; **they are not linked to the Belgrade event**.

**Sources:** new `doc_*` nodes for the official GITEX articles and the main independent pages (NBS, theblade.ai, CompanyWall, Informa/inD, StartupCafe, ARIES-TM, Algotech). The existing Blic document remains a `dcterms:source` of the event.

## What was skipped (on purpose)

- Global GITEX headline speakers (Hinton, Altman, and the rest).
- Homepage attendance counters and ICT export figures.
- Stages / Stackcon / World Exchange Summit / Investor Circle logos.
- Telekom Srbija, TS Ventures, AI Digital Belgrade office (not GITEX participation).
- `org_gitex_global` description (stale network figures) — out of the agreed event patch scope.
- Institutional `pb:hasHost` for PKS (wrong existing usage).
- VIAI directors, owners and 2025 financials; the second registry address (Bulevar vojvode Bojovića 8); no `schema:founder` of VIAI for Bojana Ličina (she is not on the register extract we used).
- Official websites that were not confirmed (SEE UP, Polish Chamber, BHAG DIGITAL, INTEGRA CITY, KAOUN, ARIES/ARICE).
- Moldova discrepancy is resolved by following the application form (Moldova included), noted in the SEE 100 description.
- KAOUN’s current parent (DWTC vs inD) is described as uncertain, with no `parentOrganization` triple.

## Dedupe

Public `/search` was run for every new person and organisation name. No existing entity was a true match (near-misses were different people, e.g. Marek Schumann, Dušan Romčević, Petar Cirković, Milos/Petar Obradović). `loc_beogradski_sajam` is new; only `loc_beogradski_sajam_hala_5` existed.

## How to apply (after explicit approval)

From a shell that can reach Fuseki (set `FUSEKI_DATASET_URL`; add basic auth if required):

```bash
cd ~/pb_dump
F="${FUSEKI_DATASET_URL}"
# Add -u "$FUSEKI_USER:$FUSEKI_PASS" to each curl if the dataset is protected.
TS=$(date +%Y%m%d-%H%M%S)

# 1. Fresh backup of the live default graph
curl -fsS -H 'Accept: application/n-triples' "$F/data" -o "backup-$TS.nt"
wc -l "backup-$TS.nt"

# 2. Apply the update (expect HTTP 204 and an empty body)
curl -sS -D - -o /tmp/gitex_update.body \
  -H 'Content-Type: application/sparql-update' \
  --data-binary @gitex/gitex_patch.rq \
  "$F/update"
# Look for: HTTP/1.1 204

# 3. Dump and compare line counts
curl -fsS -H 'Accept: application/n-triples' "$F/data" -o "after17.nt"
wc -l "backup-$TS.nt" after17.nt
# Expected: after17.nt has about 559 more lines than the backup,
# minus 9 removed lines (net +550).
# If the dump is made with pyoxigraph, compare wc -l only (language tags may be lowercased).

# 4. Spot checks
grep -c 'GITEX AI Belgrade 2027' after17.nt
grep -c '2027-05-24' after17.nt   # should no longer be the event startDate
grep loc_beogradski_sajam after17.nt | head
grep product_blade_asi after17.nt | head

# 5. Rebuild the Weaviate index from the graph (dry-run first if you prefer)
python3 scripts/rebuild_vectors_legacy_ollama.py --apply   # local/Ollama index (legacy)
# production (Oracle):
# cd /opt/peoplebalkans && docker compose run --rm -T pb-mcp python scripts/rebuild_vectors.py
```

Rollback: restore the backup (`PUT` or Fuseki `/data` replace with `backup-$TS.nt`) and rebuild the index again (production: `mcp/scripts/rebuild_vectors.py`; local: `scripts/rebuild_vectors_legacy_ollama.py --apply`).

## Local validation already done

rdflib parsed the DELETE and INSERT blocks as N-Triples, applied them to a copy of `after16.nt`, and checked:

- 44445 → 44995 triples
- event name, start date and location
- EXPO `superEvent` and PKS `partner` retained
- no Belgrade-event links for Šileris, Wiehe, Grgurić
- uuid5(NAMESPACE_URL, IRI) for every new node, and the existing event uuid still matches
- BLADE manufacturer / VIAI brand link
