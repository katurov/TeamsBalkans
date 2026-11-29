"""Settings from environment (/opt/peoplebalkans/.env is injected by docker compose).

Secrets are read here and nowhere else; never log Settings as a whole.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    fuseki_url: str = field(default_factory=lambda: _env("FUSEKI_URL", "http://127.0.0.1:3030").rstrip("/"))
    fuseki_dataset: str = field(default_factory=lambda: _env("FUSEKI_DATASET", "PeopleBalkans"))
    fuseki_user: str = field(default_factory=lambda: _env("FUSEKI_USER"))
    fuseki_pass: str = field(default_factory=lambda: _env("FUSEKI_PASS"), repr=False)
    weaviate_url: str = field(default_factory=lambda: _env("WEAVIATE_URL", "http://127.0.0.1:8080").rstrip("/"))
    weaviate_api_key: str = field(default_factory=lambda: _env("WEAVIATE_API_KEY"), repr=False)
    mcp_host: str = field(default_factory=lambda: _env("MCP_HOST", "127.0.0.1"))
    mcp_port: int = field(default_factory=lambda: _int("MCP_PORT", 7353))
    # model gateway (OpenRouter behind a local nginx, used through Weaviate modules)
    gateway_url: str = field(default_factory=lambda: _env("PB_GATEWAY_URL", "http://127.0.0.1:18080"))
    embed_model: str = field(default_factory=lambda: _env("PB_EMBED_MODEL", "openai/text-embedding-3-small"))
    rerank_model: str = field(default_factory=lambda: _env("PB_RERANK_MODEL", "cohere/rerank-v3.5"))
    llm_model: str = field(default_factory=lambda: _env("PB_LLM_MODEL", "openai/gpt-4o"))
    public_hosts: str = field(default_factory=lambda: _env("PB_PUBLIC_HOSTS", ""))
    forwarded_prefix: str = field(default_factory=lambda: _env("PB_FORWARDED_PREFIX", "/pb"))
    email_allowlist: str = field(default_factory=lambda: _env("PB_EMAIL_ALLOWLIST", ""))
    sparql_timeout_s: int = field(default_factory=lambda: _int("PB_SPARQL_TIMEOUT", 10))
    sparql_max_rows: int = field(default_factory=lambda: _int("PB_SPARQL_MAX_ROWS", 1000))
    tokens_file: str = field(default_factory=lambda: _env("PB_TOKENS_FILE", "/run/pb/tokens.json"))
    rate_limit_per_min: int = field(default_factory=lambda: _int("PB_RATE_LIMIT_PER_MIN", 60))
    ask_rate_limit_per_min: int = field(default_factory=lambda: _int("PB_ASK_RATE_LIMIT_PER_MIN", 10))
    public_base_url: str = field(default_factory=lambda: _env("PB_PUBLIC_BASE_URL", "https://teamsbalkans.teamof.top").rstrip("/"))
    oauth_db: str = field(default_factory=lambda: _env("PB_OAUTH_DB", "/var/lib/pb-oauth/oauth.sqlite"))
    catalog_ttl_s: int = field(default_factory=lambda: _int("PB_CATALOG_TTL", 900))

    @property
    def fuseki_query_url(self) -> str:
        return f"{self.fuseki_url}/{self.fuseki_dataset}/query"

    @property
    def fuseki_auth(self):
        return (self.fuseki_user, self.fuseki_pass) if self.fuseki_user else None


def get_settings() -> Settings:
    return Settings()
