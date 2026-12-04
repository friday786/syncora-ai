"""The agent loop: the LLM picks tools until it can answer from evidence."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .config import Settings
from .context import UserContext
from .documents import DocumentSearch
from .hmis_client import HmisTools
from .llm import Llm
from .privacy import Pseudonymizer
from .prompts import PATIENT_PROMPT, STAFF_PROMPT, schema_block
from .tools import ToolRuntime, tools_for

EventSink = Callable[[str, dict[str, Any]], Awaitable[None]]

TOOL_LABELS = {
    "query_hmis": "Checking hospital records",
    "find_patient": "Looking up the patient",
    "find_doctor": "Looking up doctors",
    "search_documents": "Searching hospital documents",
    "product_guide": "Checking the user guide",
    "ask_user": "Preparing a question",
}


@dataclass
class AgentResult:
    type: str  # answer | clarify | refused | error
    answer: str
    kind: str = "general"  # data | howto | document | general | clarify
    citations: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_ms: int = 0
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "kind": self.kind,
            "answer": self.answer,
            "citations": self.citations,
            "sources": self.sources,
            "toolsUsed": self.tools_used,
            "usage": {
                "llmCalls": self.llm_calls,
                "promptTokens": self.prompt_tokens,
                "completionTokens": self.completion_tokens,
            },
            "durationMs": self.duration_ms,
            "warning": self.warning,
        }


class SchemaCache:
    """Per (tenant, company, role, domains) schema text, refreshed every few minutes."""

    def __init__(self, ttl_seconds: int) -> None:
        self._ttl = ttl_seconds
        self._items: dict[tuple[Any, ...], tuple[float, str]] = {}

    async def get(self, ctx: UserContext, token: str, hmis: HmisTools) -> str:
        key = (ctx.tenant_id, ctx.company_id, ctx.role, ctx.domains, ctx.audience)
        hit = self._items.get(key)
        if hit and time.monotonic() - hit[0] < self._ttl:
            return hit[1]
        schema = await hmis.schema(token)
        text = schema_block(schema if schema.get("ok", True) else {})
        if schema.get("ok", True):
            self._items[key] = (time.monotonic(), text)
        return text


class Agent:
    def __init__(
        self,
        settings: Settings,
        llm: Llm,
        hmis: HmisTools | None = None,
        documents: DocumentSearch | None = None,
        schema_cache: SchemaCache | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.hmis = hmis
        self.documents = documents
        self.schema_cache = schema_cache or SchemaCache(settings.schema_cache_seconds)

    async def run(
        self,
        message: str,
        history: list[dict[str, str]] | None,
        ctx: UserContext,
        token: str,
        on_event: EventSink | None = None,
        hmis: HmisTools | None = None,
        documents: DocumentSearch | None = None,
    ) -> AgentResult:
        """Answer one question. ``hmis``/``documents`` are the calling hospital's own clients
        (SaaS mode); when omitted the instance defaults are used (single-hospital / tests)."""
        started = time.perf_counter()
        hmis = hmis or self.hmis
        documents = documents or self.documents
        if hmis is None or documents is None:
            raise RuntimeError("Agent.run needs an HMIS client and a document search")
        try:
            result = await asyncio.wait_for(
                self._run(message, history or [], ctx, token, on_event, hmis, documents),
                timeout=self.settings.timeout_seconds,
            )
        except asyncio.TimeoutError:
            result = AgentResult(
                type="error",
                answer="Sorry, this took too long. Please try a simpler or more specific question.",
                warning="timeout",
            )
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        return result

    async def _emit(self, on_event: EventSink | None, kind: str, payload: dict[str, Any]) -> None:
        if on_event:
            await on_event(kind, payload)

    async def _run(
        self,
        message: str,
        history: list[dict[str, str]],
        ctx: UserContext,
        token: str,
        on_event: EventSink | None,
        hmis: HmisTools,
        documents: DocumentSearch,
    ) -> AgentResult:
        pseudo = Pseudonymizer(enabled=self.settings.pseudonymize)
        runtime = ToolRuntime(
            ctx=ctx,
            token=token,
            hmis=hmis,
            documents=documents,
            pseudo=pseudo,
            max_rows=self.settings.max_rows_to_llm,
            max_cell_chars=self.settings.max_cell_chars,
        )

        if ctx.audience == "patient":
            system = PATIENT_PROMPT
        else:
            system = STAFF_PROMPT + "\n\n" + await self.schema_cache.get(ctx, token, hmis)

        turns = [
            {"role": h["role"], "content": str(h.get("content") or "")[:2000]}
            for h in history
            if h.get("role") in ("user", "assistant") and h.get("content")
        ][-self.settings.history_turns :]
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, *turns, {"role": "user", "content": message}]
        tools = tools_for(ctx)
        result = AgentResult(type="answer", answer="")

        for round_no in range(1, self.settings.max_rounds + 1):
            # Last round: no tools, the model must answer from what it has.
            offer_tools = tools if round_no < self.settings.max_rounds else None
            reply = await self.llm.complete(messages, offer_tools)
            result.llm_calls += 1
            result.prompt_tokens += reply.prompt_tokens
            result.completion_tokens += reply.completion_tokens

            calls = reply.tool_calls[: self.settings.max_tool_calls_per_round] if offer_tools else []
            if not calls:
                result.answer = pseudo.reveal(reply.content.strip())
                break

            messages.append({
                "role": "assistant",
                "content": reply.content or "",
                "tool_calls": [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                    for c in calls
                ],
            })
            for call in calls:
                await self._emit(on_event, "tool", {"name": call.name, "label": TOOL_LABELS.get(call.name, call.name)})
                output = await runtime.dispatch(call.name, call.arguments)
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(output, ensure_ascii=False, default=str),
                })
            if runtime.clarify_question:
                result.type = "clarify"
                result.kind = "clarify"
                result.answer = pseudo.reveal(runtime.clarify_question)
                break
        else:  # pragma: no cover - loop always breaks on the last round
            result.warning = "max_rounds"

        if not result.answer:
            result.type = "error"
            result.answer = "Sorry, I could not prepare an answer. Please rephrase your question."

        if result.type == "answer":
            if runtime.denied and not runtime.data_ok:
                result.type = "refused"
            if runtime.data_ok:
                result.kind = "data"
            elif runtime.docs_ok:
                result.kind = "document"
            elif runtime.guide_ok:
                result.kind = "howto"

        result.citations = runtime.citations
        result.sources = runtime.sources
        result.tools_used = runtime.tools_used
        await self._emit(on_event, "answer", result.to_dict())
        return result
