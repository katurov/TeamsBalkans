"""Thin async clients for Fuseki (read-only /query) and Weaviate (REST + GraphQL)."""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from .config import Settings
from .ns import sparql_prefix_block

log = logging.getLogger("pb_mcp.backends")


class BackendError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Fuseki:
    def __init__(self, s: Settings):
        self.s = s
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0), auth=s.fuseki_auth)

    async def _post(self, query: str, accept: str, timeout: float) -> httpx.Response:
        try:
            r = await self.client.post(
                self.s.fuseki_query_url,
                data={"query": query, "timeout": str(int(timeout * 1000))},
                headers={"Accept": accept},
                timeout=timeout + 2,
            )
        except httpx.TimeoutException:
            raise BackendError("timeout", f"граф не ответил за {timeout:.0f} с; упростите запрос или добавьте LIMIT")
        except httpx.HTTPError as e:
            raise BackendError("backend_unavailable", f"граф недоступен ({type(e).__name__})")
        if r.status_code == 400:
            first = r.text.strip().split("\n")[0][:300]
            raise BackendError("invalid_query", first)
        if r.status_code in (401, 403):
            raise BackendError("backend_unavailable", "нет доступа к графу (проверьте FUSEKI_USER/FUSEKI_PASS в /opt/peoplebalkans/.env)")
        if r.status_code == 503 or r.status_code == 504:
            raise BackendError("timeout", "запрос к графу превысил таймаут")
        if r.status_code >= 400:
            raise BackendError("backend_unavailable", f"граф вернул HTTP {r.status_code}")
        return r

    async def select(self, query: str, timeout: float = 30.0, prefixes: bool = True) -> list[dict[str, dict]]:
        q = (sparql_prefix_block() + "\n" + query) if prefixes else query
        r = await self._post(q, "application/sparql-results+json", timeout)
        return r.json().get("results", {}).get("bindings", [])

    async def raw(self, query: str, form: str, timeout: float) -> Any:
        if form in ("SELECT", "ASK"):
            r = await self._post(query, "application/sparql-results+json", timeout)
            return r.json()
        r = await self._post(query, "application/n-triples", timeout)
        return r.text

    async def ping(self) -> int:
        rows = await self.select("SELECT (COUNT(*) AS ?n) WHERE { ?s ?p ?o }", timeout=10)
        return int(rows[0]["n"]["value"]) if rows else 0

    async def aclose(self):
        await self.client.aclose()


class Weaviate:
    def __init__(self, s: Settings):
        self.s = s
        headers = {"Content-Type": "application/json"}
        if s.weaviate_api_key:
            headers["Authorization"] = f"Bearer {s.weaviate_api_key}"
        self.client = httpx.AsyncClient(base_url=s.weaviate_url, headers=headers, timeout=httpx.Timeout(60.0, connect=5.0))

    async def graphql(self, query: str, timeout: float = 60.0) -> dict:
        try:
            r = await self.client.post("/v1/graphql", content=json.dumps({"query": query}), timeout=timeout)
        except httpx.TimeoutException:
            raise BackendError("timeout", "векторный индекс не ответил вовремя")
        except httpx.HTTPError as e:
            raise BackendError("backend_unavailable", f"векторный индекс недоступен ({type(e).__name__})")
        if r.status_code >= 400:
            raise BackendError("backend_unavailable", f"векторный индекс вернул HTTP {r.status_code}")
        data = r.json()
        if data.get("errors"):
            msg = "; ".join(str(e.get("message", ""))[:200] for e in data["errors"])
            raise BackendError("index_error", msg)
        return data.get("data", {})

    async def classes(self) -> list[str]:
        r = await self.client.get("/v1/schema", timeout=10)
        r.raise_for_status()
        return [c["class"] for c in r.json().get("classes", [])]

    async def count(self, cls: str) -> int:
        d = await self.graphql(f"{{ Aggregate {{ {cls} {{ meta {{ count }} }} }} }}", timeout=10)
        return int(d["Aggregate"][cls][0]["meta"]["count"])

    async def aclose(self):
        await self.client.aclose()


def gql_str(s: str) -> str:
    """Quote a Python string as a GraphQL string literal."""
    return json.dumps(s, ensure_ascii=False)
