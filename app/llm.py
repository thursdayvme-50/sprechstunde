"""Streaming LLM adapters with tool calling.

Every provider exposes the same interface:

    async for event in provider.stream(system, history, tools):
        TextDelta(text) | ToolCall(id, name, arguments)

History is kept in a provider-neutral format (see `Turn`) and converted per request,
so switching LLM_PROVIDER doesn't change any call logic.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol, Union


@dataclass
class TextDelta:
    text: str


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


Event = Union[TextDelta, ToolCall]


@dataclass
class Turn:
    """One entry of neutral history.

    role "user":       text = caller speech
    role "assistant":  text = what Lena said, tool_calls = tools she called
    role "tool":       tool_results = [(tool_call_id, result_text)]
    """

    role: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[tuple[str, str]] = field(default_factory=list)


class LLMProvider(Protocol):
    def stream(self, system: str, history: list[Turn], tools: list[dict[str, Any]]) -> AsyncIterator[Event]: ...


# --------------------------------------------------------------------------- Anthropic
class AnthropicProvider:
    def __init__(self, model: str, max_tokens: int, client: Any | None = None) -> None:
        from anthropic import AsyncAnthropic

        self.client = client or AsyncAnthropic()
        self.model = model
        self.max_tokens = max_tokens

    @staticmethod
    def _messages(history: list[Turn]) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = []
        for t in history:
            if t.role == "user":
                msgs.append({"role": "user", "content": t.text or "..."})
            elif t.role == "assistant":
                content: list[dict[str, Any]] = []
                if t.text:
                    content.append({"type": "text", "text": t.text})
                for tc in t.tool_calls:
                    content.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
                msgs.append({"role": "assistant", "content": content or [{"type": "text", "text": "..."}]})
            elif t.role == "tool":
                msgs.append({
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": i, "content": r} for i, r in t.tool_results],
                })
        # The call opens with Lena's greeting, but the API wants a user message first.
        if msgs and msgs[0]["role"] == "assistant":
            msgs.insert(0, {"role": "user", "content": "[EVENT] The call connected."})
        # Anthropic requires alternating roles; merge consecutive user messages.
        merged: list[dict[str, Any]] = []
        for m in msgs:
            if merged and merged[-1]["role"] == m["role"] == "user":
                prev, cur = merged[-1]["content"], m["content"]
                prev_list = prev if isinstance(prev, list) else [{"type": "text", "text": prev}]
                cur_list = cur if isinstance(cur, list) else [{"type": "text", "text": cur}]
                # tool_result blocks must come first in a user message
                blocks = prev_list + cur_list
                blocks.sort(key=lambda b: 0 if b.get("type") == "tool_result" else 1)
                merged[-1]["content"] = blocks
            else:
                merged.append(m)
        return merged

    async def stream(self, system: str, history: list[Turn], tools: list[dict[str, Any]]) -> AsyncIterator[Event]:
        anthropic_tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools
        ]
        async with self.client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=self._messages(history),
            tools=anthropic_tools,
        ) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and getattr(event.delta, "type", "") == "text_delta":
                    yield TextDelta(event.delta.text)
            final = await stream.get_final_message()
        for block in final.content:
            if block.type == "tool_use":
                yield ToolCall(id=block.id, name=block.name, arguments=dict(block.input or {}))


# --------------------------------------------------------------------------- OpenAI
class OpenAIProvider:
    def __init__(self, model: str, max_tokens: int, client: Any | None = None,
                 api_key: str | None = None, base_url: str | None = None) -> None:
        from openai import AsyncOpenAI

        kw: dict[str, Any] = {}
        if api_key:
            kw["api_key"] = api_key
        if base_url:
            kw["base_url"] = base_url
        self.client = client or AsyncOpenAI(**kw)
        self.model = model
        self.max_tokens = max_tokens

    @staticmethod
    def _messages(system: str, history: list[Turn]) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for t in history:
            if t.role == "user":
                msgs.append({"role": "user", "content": t.text})
            elif t.role == "assistant":
                m: dict[str, Any] = {"role": "assistant", "content": t.text or ""}
                if t.tool_calls:
                    m["tool_calls"] = [
                        {"id": tc.id, "type": "function",
                         "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                        for tc in t.tool_calls
                    ]
                msgs.append(m)
            elif t.role == "tool":
                for i, r in t.tool_results:
                    msgs.append({"role": "tool", "tool_call_id": i, "content": r})
        return msgs

    async def stream(self, system: str, history: list[Turn], tools: list[dict[str, Any]]) -> AsyncIterator[Event]:
        oa_tools = [{"type": "function", "function": t} for t in tools]
        resp = await self.client.chat.completions.create(
            model=self.model,
            messages=self._messages(system, history),
            tools=oa_tools,
            max_tokens=self.max_tokens,
            stream=True,
        )
        pending: dict[int, dict[str, str]] = {}
        async for chunk in resp:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                yield TextDelta(delta.content)
            for tc in delta.tool_calls or []:
                slot = pending.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        for slot in pending.values():
            try:
                args = json.loads(slot["args"] or "{}")
            except json.JSONDecodeError:
                args = {}
            yield ToolCall(id=slot["id"], name=slot["name"], arguments=args)


def make_provider(
    name: str,
    anthropic_model: str,
    openai_model: str,
    max_tokens: int,
    openai_base_url: str = "",
    deepseek_model: str = "deepseek-chat",
) -> LLMProvider:
    if name == "deepseek":
        key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("OPENAI_API_KEY")
        return OpenAIProvider(
            deepseek_model, max_tokens, api_key=key, base_url=openai_base_url or "https://api.deepseek.com"
        )
    if name == "openai":
        return OpenAIProvider(openai_model, max_tokens, base_url=openai_base_url or None)
    return AnthropicProvider(anthropic_model, max_tokens)
