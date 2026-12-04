"""FastAPI app. Internal network only: every call must carry a context token signed by a
registered hospital's HMIS API.

    POST /v1/chat          -> JSON result
    POST /v1/chat/stream   -> Server-Sent Events: `tool` progress events, then one `answer` event
    GET  /health

Headers on every chat call:
    X-Tenant-Id          which hospital (optional when only one tenant is configured)
    X-Assistant-Context  HMAC-signed user context, verified with that hospital's secret
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .agent import Agent
from .config import Settings, load_settings
from .context import ContextError, UserContext, verify
from .documents import DocumentSearch, NoDocuments, QdrantDocuments
from .hmis_client import HmisClient, HmisTools
from .llm import OpenAiCompatibleLlm
from .tenants import Tenant, TenantError, TenantRegistry

HEARTBEAT_SECONDS = 15.0

log = logging.getLogger("syncora_ai")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class HistoryTurn(BaseModel):
    role: str
    content: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=20)
    conversationId: str | None = None


@dataclass
class TenantServices:
    tenant: Tenant
    hmis: HmisTools
    documents: DocumentSearch


def build_tenant_services(
    settings: Settings, registry: TenantRegistry, http: httpx.AsyncClient
) -> dict[str, TenantServices]:
    out: dict[str, TenantServices] = {}
    for t in registry.all():
        docs: DocumentSearch = (
            QdrantDocuments(settings.qdrant_url, t.documents_collection, settings.embedding_model)
            if settings.qdrant_url
            else NoDocuments()
        )
        out[t.id] = TenantServices(t, HmisClient(t.hmis_base_url, client=http), docs)
    return out


def create_app(
    settings: Settings | None = None,
    agent: Agent | None = None,
    tenants: TenantRegistry | None = None,
    services: dict[str, TenantServices] | None = None,
) -> FastAPI:
    """``agent``/``tenants``/``services`` are injected by tests; production builds them from env."""
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        s = settings or load_settings()
        registry = tenants or TenantRegistry.load(default_collection=s.documents_collection)
        state["settings"] = s
        state["tenants"] = registry
        http: httpx.AsyncClient | None = None
        if services is not None:
            state["services"] = services
        else:
            http = httpx.AsyncClient(timeout=s.hmis_timeout_seconds)
            state["services"] = build_tenant_services(s, registry, http)
        state["agent"] = agent or Agent(
            s, OpenAiCompatibleLlm(s.llm_base_url, s.llm_api_key, s.llm_model, s.llm_temperature, s.llm_timeout_seconds)
        )
        log.info("SynCora AI started for %d hospital(s): %s", len(registry.all()),
                 ", ".join(t.id for t in registry.all()))
        try:
            yield
        finally:
            if http is not None:
                await http.aclose()

    app = FastAPI(title="SynCora AI", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None)

    def _authorize(tenant_id: str | None, token: str | None) -> tuple[TenantServices, UserContext]:
        try:
            tenant = state["tenants"].resolve(tenant_id)
        except TenantError as exc:
            raise HTTPException(status_code=401, detail=f"invalid tenant: {exc}") from exc
        try:
            ctx = verify(token, tenant.shared_secret)
        except ContextError as exc:
            raise HTTPException(status_code=401, detail=f"invalid assistant context: {exc}") from exc
        # A token that names a tenant must be used only with that tenant.
        if ctx.tenant_id and ctx.tenant_id != tenant.id:
            raise HTTPException(status_code=401, detail="invalid assistant context: tenant mismatch")
        if not ctx.tenant_id:
            ctx = UserContext(**{**ctx.__dict__, "tenant_id": tenant.id})
        return state["services"][tenant.id], ctx

    @app.get("/health")
    async def health() -> dict[str, Any]:
        s: Settings = state["settings"]
        return {
            "ok": True,
            "model": s.llm_model,
            "documents": bool(s.qdrant_url),
            "tenants": len(state["tenants"].all()),
        }

    @app.post("/v1/chat")
    async def chat(
        body: ChatRequest,
        x_assistant_context: str | None = Header(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        token = x_assistant_context or ""
        svc, ctx = _authorize(x_tenant_id, token)
        try:
            result = await state["agent"].run(
                body.message, [h.model_dump() for h in body.history], ctx, token,
                hmis=svc.hmis, documents=svc.documents,
            )
        except Exception:  # noqa: BLE001
            log.exception("assistant turn failed (tenant %s, trace %s)", ctx.tenant_id, ctx.trace_id)
            raise HTTPException(status_code=502, detail="assistant failed") from None
        return result.to_dict()

    @app.post("/v1/chat/stream")
    async def chat_stream(
        body: ChatRequest,
        x_assistant_context: str | None = Header(default=None),
        x_tenant_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        token = x_assistant_context or ""
        svc, ctx = _authorize(x_tenant_id, token)
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def sink(kind: str, payload: dict[str, Any]) -> None:
            await queue.put((kind, payload))

        async def worker() -> None:
            try:
                await state["agent"].run(
                    body.message, [h.model_dump() for h in body.history], ctx, token, sink,
                    hmis=svc.hmis, documents=svc.documents,
                )
            except Exception:  # noqa: BLE001
                log.exception("assistant stream failed (tenant %s, trace %s)", ctx.tenant_id, ctx.trace_id)
                await queue.put(("error", {"type": "error", "answer": "The assistant failed. Please try again."}))
            finally:
                await queue.put(None)

        async def events() -> AsyncIterator[bytes]:
            task = asyncio.create_task(worker())
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        # SSE comment: keeps proxies (IIS ARR, nginx, the Angular dev proxy) from
                        # closing an idle connection while the model is still thinking. Clients ignore it.
                        yield b": ping\n\n"
                        continue
                    if item is None:
                        break
                    kind, payload = item
                    yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n".encode()
            finally:
                task.cancel()

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
