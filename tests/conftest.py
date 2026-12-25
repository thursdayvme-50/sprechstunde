from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

import pytest

from app.config import Settings
from app.llm import Event, TextDelta, ToolCall, Turn
from app.store import Store


class FakeLLM:
    """Plays back scripted replies; each call to stream() consumes the next script entry."""

    def __init__(self, scripts: list[list[Event]], delay: float = 0.0) -> None:
        self.scripts = list(scripts)
        self.delay = delay
        self.calls: list[list[Turn]] = []

    async def stream(self, system: str, history: list[Turn], tools: list[dict[str, Any]]) -> AsyncIterator[Event]:
        self.calls.append(list(history))
        script = self.scripts.pop(0) if self.scripts else [TextDelta("Okay.")]
        for ev in script:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield ev


def text(*parts: str) -> list[Event]:
    return [TextDelta(p) for p in parts]


def tool(tool_name: str, /, **args: Any) -> ToolCall:
    return ToolCall(id=f"call_{tool_name}", name=tool_name, arguments=args)


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(str(tmp_path / "test.db"))


@pytest.fixture
def cfg(tmp_path) -> Settings:
    return Settings(
        public_url="https://example.ngrok.app",
        twilio_account_sid="ACtest",
        twilio_auth_token="secret-token",
        twilio_phone_number="+15550001111",
        validate_twilio_signature=False,
        demo_access_code="judge-2027",
        db_path=str(tmp_path / "app.db"),
    )


SETUP = {"type": "setup", "sessionId": "VX1", "callSid": "CA1", "from": "+4915112345678",
         "to": "+15550001111", "direction": "inbound"}
