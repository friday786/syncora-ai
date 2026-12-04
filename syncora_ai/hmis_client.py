"""Client for one hospital's HMIS API internal assistant tool endpoints (the "bridge").

SynCora AI never holds database credentials and never connects to SQL Server. The model writes
the SQL; the hospital's own .NET API checks it and runs it with its read-only login (configured
in that server's appsettings.json). That API stays the single source of truth for safety:
JWT-derived user context, role -> table policy, ScriptDom SQL guard, read-only SQL login with
column grants, row-level security per company, PII column masking and row caps.
"""
from __future__ import annotations

from typing import Any, Protocol

import httpx

from .context import HEADER


class HmisTools(Protocol):
    async def schema(self, token: str) -> dict[str, Any]: ...
    async def query(self, token: str, sql: str, purpose: str) -> dict[str, Any]: ...
    async def find_patient(self, token: str, **criteria: Any) -> dict[str, Any]: ...
    async def find_doctor(self, token: str, **criteria: Any) -> dict[str, Any]: ...
    async def guide(self, token: str, question: str) -> dict[str, Any]: ...


class HmisClient:
    def __init__(self, base_url: str, timeout: float = 30.0, client: httpx.AsyncClient | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.post(
                f"{self._base}/api/internal/assistant/{path}", json=body, headers={HEADER: token}
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"HMIS API unreachable: {exc.__class__.__name__}"}
        if resp.status_code in (401, 403):
            return {"ok": False, "error": "access denied for this user", "denied": True}
        try:
            data = resp.json()
        except ValueError:
            return {"ok": False, "error": f"HMIS API returned HTTP {resp.status_code}"}
        if resp.status_code >= 400 and "ok" not in data:
            data = {"ok": False, "error": data.get("detail") or data.get("title") or f"HTTP {resp.status_code}"}
        return data

    async def schema(self, token: str) -> dict[str, Any]:
        return await self._post("schema", token, {})

    async def query(self, token: str, sql: str, purpose: str) -> dict[str, Any]:
        return await self._post("query", token, {"sql": sql, "purpose": purpose})

    async def find_patient(self, token: str, **criteria: Any) -> dict[str, Any]:
        return await self._post("find-patient", token, criteria)

    async def find_doctor(self, token: str, **criteria: Any) -> dict[str, Any]:
        return await self._post("find-doctor", token, criteria)

    async def guide(self, token: str, question: str) -> dict[str, Any]:
        return await self._post("guide", token, {"question": question})
