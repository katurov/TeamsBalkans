# PeopleBalkans MCP server (`mcp/`)

Python MCP server (official `mcp` SDK 1.30, FastMCP, Streamable HTTP) over the PeopleBalkans knowledge graph
(Apache Jena Fuseki) and its hybrid search index (Weaviate, `PB_*` classes). Static Bearer tokens and an embedded
OAuth 2.1 authorization server for custom connectors in Gemini, Claude and ChatGPT.

The full documentation is in the repository root: [`../README.md`](../README.md); every file is described in
[`../FILES.md`](../FILES.md). Quick start:

```bash
cp .env.example .env            # fill in Fuseki / Weaviate settings (never commit .env)
pip install -r requirements-dev.txt
python -m pytest -q -m "not live"   # offline tests
python -m pb_mcp.server             # listens on MCP_HOST:MCP_PORT (default 127.0.0.1:7353), endpoint /mcp
```
