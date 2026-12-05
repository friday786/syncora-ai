from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Service-wide settings. Per-hospital values (secret, HMIS URL) live in tenants.py."""

    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float = 0.1
    max_rounds: int = 6
    max_tool_calls_per_round: int = 4
    timeout_seconds: float = 90.0
    max_rows_to_llm: int = 50
    max_cell_chars: int = 200
    pseudonymize: bool = True
    qdrant_url: str = ""
    documents_collection: str = "hospital_documents"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    schema_cache_seconds: int = 600
    history_turns: int = 8
    hmis_timeout_seconds: float = 30.0
    llm_timeout_seconds: float = 60.0


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    return Settings(
        llm_base_url=(env.get("LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/"),
        llm_api_key=env.get("LLM_API_KEY") or "",
        llm_model=env.get("LLM_MODEL") or "gpt-4o-mini",
        llm_temperature=float(env.get("LLM_TEMPERATURE") or 0.1),
        max_rounds=int(env.get("AGENT_MAX_ROUNDS") or 6),
        max_tool_calls_per_round=int(env.get("AGENT_MAX_TOOL_CALLS_PER_ROUND") or 4),
        timeout_seconds=float(env.get("AGENT_TIMEOUT_SECONDS") or 90),
        max_rows_to_llm=int(env.get("AGENT_MAX_ROWS_TO_LLM") or 50),
        pseudonymize=_bool(env.get("PSEUDONYMIZE"), True),
        qdrant_url=(env.get("QDRANT_URL") or "").strip().rstrip("/"),
        documents_collection=env.get("DOCUMENTS_COLLECTION") or "hospital_documents",
        embedding_model=env.get("EMBEDDING_MODEL")
        or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        schema_cache_seconds=int(env.get("SCHEMA_CACHE_SECONDS") or 600),
        hmis_timeout_seconds=float(env.get("HMIS_TIMEOUT_SECONDS") or 30),
        llm_timeout_seconds=float(env.get("LLM_TIMEOUT_SECONDS") or 60),
    )
