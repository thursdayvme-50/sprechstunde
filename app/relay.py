"""One ConversationRelay WebSocket session = one phone call.

Twilio does speech-to-text and text-to-speech; this class receives caller text
("prompt"), streams Lena's reply back token by token ("text"), handles barge-in
("interrupt"), keypad presses ("dtmf"), tool calls, and the end of the call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable

from .llm import LLMProvider, TextDelta, ToolCall, Turn
from .store import Store
from .tutor import LANGS, TOOLS, Lesson, build_system_prompt, welcome_greeting

log = logging.getLogger("sprechstunde.relay")

Send = Callable[[dict[str, Any]], Awaitable[None]]
OnFinish = Callable[[Lesson, str, dict[str, Any]], Awaitable[None]]

MAX_TOOL_ROUNDS = 4
_TTS_UNSAFE = re.compile(r"[*_#`~>|\[\]]")

DTMF_EVENTS = {
    "1": "[EVENT] The caller pressed 1: please speak more slowly and use simpler words from now on.",
    "2": "[EVENT] The caller pressed 2: they want a new conversation topic. Suggest one fitting their level.",
    "3": "[EVENT] The caller pressed 3: briefly explain your last correction in English, then return to German.",
    "0": "[EVENT] The caller pressed 0: they want to finish. Give the short summary, say goodbye and call end_call.",
}


def spoken_seconds(text: str) -> float:
    """Rough time the TTS needs to say `text`, so we don't hang up mid-goodbye."""
    return min(12.0, max(1.5, len(text) * 0.075))


class RelaySession:
    def __init__(self, send: Send, llm: LLMProvider, store: Store, on_finish: OnFinish | None = None,
                 end_delay: Callable[[str], float] = spoken_seconds, silence_timeout: float = 0.0) -> None:
        self.send = send
        self.llm = llm
        self.store = store
        self.on_finish = on_finish
        self.end_delay = end_delay
        self.silence_timeout = silence_timeout
        self.lesson: Lesson | None = None
        self.system = ""
        self.history: list[Turn] = []
        self.caller = ""
        self.call_info: dict[str, Any] = {}
        self._task: asyncio.Task | None = None
        self._silence_task: asyncio.Task | None = None
        self._reprompted = False
        self._finished = False
        self.closed = False

    # ------------------------------------------------------------------ inbound
    async def handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "setup":
            await self._on_setup(msg)
        elif kind == "prompt":
            if msg.get("last", True) and (msg.get("voicePrompt") or "").strip():
                spoken = msg["voicePrompt"].strip()
                log.info("[Caller] %s", spoken)
                self._reprompted = False
                self._cancel_silence()
                await self._start_reply(Turn("user", text=spoken))
        elif kind == "interrupt":
            await self._on_interrupt(msg)
        elif kind == "dtmf":
            digit = str(msg.get("digit"))
            event = DTMF_EVENTS.get(digit)
            if event:
                log.info("[Keypad] %s", digit)
                self._reprompted = False
                self._cancel_silence()
                await self._start_reply(Turn("user", text=event))
        elif kind == "error":
            log.warning("ConversationRelay error: %s", msg.get("description"))
        else:
            log.debug("ignoring message %s", kind)

    async def _on_setup(self, msg: dict[str, Any]) -> None:
        direction = msg.get("direction", "inbound")
        self.caller = msg.get("to") if direction.startswith("outbound") else msg.get("from")
        self.caller = self.caller or ""
        self.call_info = {k: msg.get(k) for k in ("callSid", "sessionId", "direction")}
        learner = self.store.get_learner(self.caller)
        self.lesson = Lesson(learner=learner)
        self.system = build_system_prompt(learner)
        # The greeting was already spoken by TwiML's welcomeGreeting; keep it in history for context.
        self.history.append(Turn("assistant", text=welcome_greeting(learner)))
        log.info("call %s started (returning=%s)", self.call_info.get("callSid"), not learner.is_new)
        self._arm_silence()

    async def _on_interrupt(self, msg: dict[str, Any]) -> None:
        self._cancel_silence()
        await self._cancel_reply()
        heard = (msg.get("utteranceUntilInterrupt") or "").strip()
        # The caller only heard part of the last reply: make history reflect that.
        for turn in reversed(self.history):
            if turn.role == "assistant" and turn.text:
                turn.text = (heard + " …") if heard else "…"
                break

    # ------------------------------------------------------------------ replies
    async def _start_reply(self, user_turn: Turn) -> None:
        if self.lesson is None or self._finished:
            return
        await self._cancel_reply()
        self.history.append(user_turn)
        self._task = asyncio.create_task(self._reply())

    async def _cancel_reply(self) -> None:
        task, self._task = self._task, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._sanitize_history()

    def _sanitize_history(self) -> None:
        """After a cancelled reply: drop empty turns and tool calls that never got results."""
        cleaned: list[Turn] = []
        for i, turn in enumerate(self.history):
            if turn.role == "assistant" and turn.tool_calls:
                nxt = self.history[i + 1] if i + 1 < len(self.history) else None
                if not (nxt and nxt.role == "tool"):
                    turn.tool_calls = []
            if turn.role == "assistant" and not turn.text and not turn.tool_calls:
                continue
            cleaned.append(turn)
        self.history = cleaned

    def _cancel_silence(self) -> None:
        task, self._silence_task = self._silence_task, None
        if task and not task.done():
            task.cancel()

    def _arm_silence(self) -> None:
        self._cancel_silence()
        if (
            self.silence_timeout > 0
            and not self._finished
            and not self.closed
            and not self._reprompted
            and self.lesson is not None
            and not self.lesson.end_requested
        ):
            self._silence_task = asyncio.create_task(self._on_silence_timeout())

    async def _on_silence_timeout(self) -> None:
        try:
            await asyncio.sleep(self.silence_timeout)
        except asyncio.CancelledError:
            return
        self._reprompted = True
        await self._start_reply(
            Turn(
                "user",
                text="[EVENT] The caller has been silent for a while. Gently check in simple German if they are still there or offer an easier question.",
            )
        )

    async def _reply(self) -> None:
        assert self.lesson is not None
        spoken_total = ""
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                t_round = time.monotonic()
                turn = Turn("assistant")
                self.history.append(turn)  # appended up front so an interrupt can truncate it
                first = True
                async for event in self.llm.stream(self.system, self.history[:-1], TOOLS):
                    if isinstance(event, TextDelta):
                        token = _TTS_UNSAFE.sub("", event.text)
                        if not token:
                            continue
                        msg: dict[str, Any] = {"type": "text", "token": token, "last": False}
                        if first:
                            msg["lang"] = LANGS[self.lesson.language]
                            log.info("first_token_ms=%.0f lang=%s", (time.monotonic() - t_round) * 1000, msg["lang"])
                            first = False
                        turn.text += token
                        await self.send(msg)
                    elif isinstance(event, ToolCall):
                        turn.tool_calls.append(event)
                if turn.text:
                    log.info("[Lena] %s", turn.text)
                    spoken_total += turn.text
                    await self.send({"type": "text", "token": "", "last": True})
                if not turn.tool_calls:
                    break
                results = []
                for call in turn.tool_calls:
                    log.info("[Tool] %s(%s)", call.name, json.dumps(call.arguments, ensure_ascii=False))
                    result, outgoing = self.lesson.run_tool(call.name, call.arguments)
                    results.append((call.id, result))
                    for out in outgoing:
                        await self.send(out)
                self.history.append(Turn("tool", tool_results=results))
                if turn.text and (
                    self.lesson.end_requested or all(c.name != "switch_language" for c in turn.tool_calls)
                ):
                    break  # reply already spoken; silent tools don't need a second turn
            self._sanitize_history()
            if self.lesson.end_requested:
                await asyncio.sleep(self.end_delay(spoken_total))
                await self.finish(hang_up=True)
            else:
                self._arm_silence()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("reply failed")
            fallback = "Entschuldigung, ich habe dich nicht verstanden. Kannst du das noch einmal sagen?"
            self.history.append(Turn("assistant", text=fallback))
            await self.send({"type": "text", "token": fallback, "last": True})

    # ------------------------------------------------------------------ end of call
    async def finish(self, hang_up: bool = False) -> None:
        if self._finished or self.lesson is None:
            return
        self._finished = True
        recap = self.lesson.finish()
        self.store.save_learner(self.lesson.learner)
        if hang_up and not self.closed:
            await self.send({"type": "end", "handoffData": json.dumps({"reason": "lesson-complete"})})
        if self.on_finish:
            try:
                await self.on_finish(self.lesson, self.caller, recap)
            except Exception:
                log.exception("on_finish failed")

    async def close(self) -> None:
        """WebSocket closed (caller hung up, or we ended the session)."""
        self.closed = True
        self._cancel_silence()
        await self._cancel_reply()
        await self.finish(hang_up=False)
