---
name: people-balkans-analyst
description: >-
  Analytical skill for exploring the PeopleBalkans knowledge graph (events, speakers, organisations, talks, quotes)
  through the PeopleBalkans MCP server https://teamsbalkans.teamof.top/mcp.
---

# PeopleBalkans Analyst Skill

This skill teaches agents how to work effectively with the **PeopleBalkans** knowledge graph and vector index through
the MCP server **`https://teamsbalkans.teamof.top/mcp`** (Streamable HTTP; access with a personal token via
`Authorization: Bearer <token>` or OAuth, see the repository README).

---

## ⚠️ HARD ARCHITECTURAL RULE

> [!CAUTION]
> It is **STRICTLY FORBIDDEN** to read local `.ttl`/`.nt` files, files under `documents/`, or to use `grep` / bash over the repository to answer questions!
> **ALL DATA MUST COME EXCLUSIVELY THROUGH THE PeopleBalkans MCP TOOLS.**

---

## 1. MCP tools

| Tool | Use it for |
|---|---|
| `search(query, type, city, limit, alpha, offset)` | Full-text + semantic search for speakers, talks, topics, companies, cities. `type`: `all`, `entity`, `event`, `talk`, `block` (transcripts/documents), `quote` |
| `get_profile(id, detail)` | Ready-made dossier of a person, venue or organisation: roles, links, affiliations, related talks. `id`: slug (`person_pavel_katurov`), `pbe:` CURIE, full IRI or UUID |
| `find_events(topic, city, organizer, …, sort)` | Events and talks by topic, city, organiser and dates |
| `connections(a, b, max_hops)` | How two entities are connected (shortest paths in the graph) |
| `get_talk(id, transcript_offset, transcript_blocks)` | A talk or event in detail with paged transcript text |
| `ask(question)` | A short sourced answer generated from the index (costs model tokens; use after search when a synthesis is needed) |
| `query_sparql(query, limit)` | Exact read-only lookups; standard prefixes (`pb:`, `pbe:`, `schema:` …) are added automatically |

Resource `pb://entity/{slug}` returns an entity dossier as Markdown. Prompts: `meeting_dossier`, `events_digest`,
`who_works_on`.

Typical order: `search` → `get_profile` / `get_talk` → `connections`; `find_events` for filtered event lists;
`query_sparql` for exact counts and lists. Contacts (emails, phones) are masked by the server — never try to
reconstruct them.

---

## 2. Answer formatting standards

Every answer to the user **must** follow this structure:

1. **A direct, concise answer to the question:**
   * No prefatory filler — start with the substance.
2. **A structured block of key facts:**
   * Use tidy lists or a compact table (People, Roles, Organisations, Dates, Locations).
3. **Short excerpts / quotes (Concise Quotes):**
   * If you quote a talk or restate a speaker’s point, **always strip any boilerplate**:
     * ❌ Do not output document headers such as `## 📋 Информация о событии`, `Хронометраж: 19:34`.
     * ❌ Do not output technical UUIDs, URNs or hashes.
     * ✅ Give only a live quote or a short speaker takeaway (1–3 sentences).
4. **Sources (Prooflinks):**
   * End the answer with the ids returned by the tools and their canonical IRIs (`https://teamsbalkans.teamof.top/entity/...`).
