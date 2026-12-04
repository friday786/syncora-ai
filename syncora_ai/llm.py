"""LLM adapter. Any OpenAI-compatible chat-completions endpoint with tool calling works
(OpenAI, Groq, DeepSeek, OpenRouter, Gemini's OpenAI mode, a local vLLM/Ollama)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text from the model


@dataclass
class LlmReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Llm(Protocol):
    model: str

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LlmReply: ...


class OpenAiCompatibleLlm:
    def __init__(self, base_url: str, api_key: str, model: str, temperature: float = 0.1, timeout: float = 60) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self._temperature = temperature
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key or "not-set", timeout=timeout, max_retries=2)

    async def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> LlmReply:
        kwargs: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self._temperature}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        resp = await self._client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls = [
            ToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments or "{}")
            for tc in (msg.tool_calls or [])
        ]
        usage = resp.usage
        return LlmReply(
            content=msg.content or "",
            tool_calls=calls,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )
