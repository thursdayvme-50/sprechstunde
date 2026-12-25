from __future__ import annotations

import asyncio

import pytest

from app.llm import AnthropicProvider, OpenAIProvider, ToolCall, Turn, make_provider
from app.relay import RelaySession

from .conftest import SETUP, FakeLLM, text, tool


class Recorder:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def __call__(self, msg: dict) -> None:
        self.sent.append(msg)

    def spoken(self) -> str:
        return "".join(m["token"] for m in self.sent if m["type"] == "text")


async def make_session(llm, store, **kw):
    rec = Recorder()
    session = RelaySession(send=rec, llm=llm, store=store, end_delay=lambda _: 0, **kw)
    await session.handle(SETUP)
    return session, rec


async def wait_reply(session):
    if session._task:
        await session._task


@pytest.mark.asyncio
async def test_prompt_streams_tokens_with_lang_and_last(store):
    session, rec = await make_session(FakeLLM([text("Hallo ", "Anna!")]), store)
    await session.handle({"type": "prompt", "voicePrompt": "Ich heiße Anna.", "last": True})
    await wait_reply(session)
    texts = [m for m in rec.sent if m["type"] == "text"]
    assert texts[0]["lang"] == "de-DE"
    assert "lang" not in texts[1]
    assert texts[-1] == {"type": "text", "token": "", "last": True}
    assert rec.spoken() == "Hallo Anna!"


@pytest.mark.asyncio
async def test_markdown_is_stripped_for_tts(store):
    session, rec = await make_session(FakeLLM([text("**Super**, ", "_genau_!")]), store)
    await session.handle({"type": "prompt", "voicePrompt": "Ja", "last": True})
    await wait_reply(session)
    assert rec.spoken() == "Super, genau!"


@pytest.mark.asyncio
async def test_tool_round_trip_records_correction(store):
    llm = FakeLLM([
        text("Ah, du bist nach Berlin gegangen! Wann?") + [
            tool("log_correction", said="habe gegangen", correct="bin gegangen",
                 category="auxiliary haben/sein", tip="Movement verbs use sein")],
        text("Should not be spoken twice."),
    ])
    session, rec = await make_session(llm, store)
    await session.handle({"type": "prompt", "voicePrompt": "Ich habe nach Berlin gegangen.", "last": True})
    await wait_reply(session)
    assert session.lesson.corrections[0]["correct"] == "bin gegangen"
    roles = [t.role for t in session.history]
    assert roles == ["assistant", "user", "assistant", "tool"]
    assert len(llm.calls) == 1
    assert rec.spoken() == "Ah, du bist nach Berlin gegangen! Wann?"


@pytest.mark.asyncio
async def test_silent_tool_without_text_continues_to_reply(store):
    llm = FakeLLM([
        [tool("set_learner_profile", name="Max", level="A1")],
        text("Hallo Max!"),
    ])
    session, rec = await make_session(llm, store)
    await session.handle({"type": "prompt", "voicePrompt": "Ich heiße Max.", "last": True})
    await wait_reply(session)
    assert len(llm.calls) == 2
    assert rec.spoken() == "Hallo Max!"


@pytest.mark.asyncio
async def test_switch_language_sends_language_message_then_english_reply(store):
    llm = FakeLLM([[tool("switch_language", language="en")], text("In English: use sein here.")])
    session, rec = await make_session(llm, store)
    await session.handle({"type": "dtmf", "digit": "3"})
    await wait_reply(session)
    lang_msgs = [m for m in rec.sent if m["type"] == "language"]
    assert lang_msgs == [{"type": "language", "ttsLanguage": "en-US", "transcriptionLanguage": "en-US"}]
    first_text = next(m for m in rec.sent if m["type"] == "text")
    assert first_text["lang"] == "en-US"
    assert "[EVENT] The caller pressed 3" in session.history[1].text


@pytest.mark.asyncio
async def test_end_call_saves_learner_and_hangs_up(store):
    finished = {}

    async def on_finish(lesson, caller, recap):
        finished.update(caller=caller, recap=recap)

    llm = FakeLLM([
        [tool("set_learner_profile", name="Anna", level="A2", goals="moving to Berlin"),
         tool("add_vocabulary", word="die Wohnung", meaning="apartment")],
        text("Tschüss Anna, bis morgen!") + [tool("end_call", praise="Good questions", practise="Perfekt with sein")],
    ])
    session, rec = await make_session(llm, store, on_finish=on_finish)
    await session.handle({"type": "prompt", "voicePrompt": "Ich muss jetzt gehen.", "last": True})
    await wait_reply(session)

    assert rec.sent[-1]["type"] == "end"
    learner = store.get_learner("+4915112345678")
    assert (learner.name, learner.level, learner.calls) == ("Anna", "A2", 1)
    assert learner.vocabulary == [{"word": "die Wohnung", "meaning": "apartment"}]
    assert finished["caller"] == "+4915112345678"
    assert finished["recap"]["practise"] == "Perfekt with sein"

    # closing the socket afterwards must not finish twice
    await session.close()
    assert store.get_learner("+4915112345678").calls == 1


@pytest.mark.asyncio
async def test_interrupt_cancels_reply_and_truncates_history(store):
    llm = FakeLLM([text("Das ist ", "eine sehr ", "lange ", "Antwort ", "über ", "Berlin.")], delay=0.05)
    session, rec = await make_session(llm, store)
    await session.handle({"type": "prompt", "voicePrompt": "Erzähl mir von Berlin.", "last": True})
    await asyncio.sleep(0.12)
    await session.handle({"type": "interrupt", "utteranceUntilInterrupt": "Das ist eine",
                          "durationUntilInterruptMs": 900})
    assert session._task is None
    assert session.history[-1].role == "assistant"
    assert session.history[-1].text == "Das ist eine …"


@pytest.mark.asyncio
async def test_new_prompt_while_generating_replaces_reply(store):
    llm = FakeLLM([text("a", "b", "c", "d"), text("Neue Antwort.")], delay=0.05)
    session, rec = await make_session(llm, store)
    await session.handle({"type": "prompt", "voicePrompt": "Erste Frage", "last": True})
    await asyncio.sleep(0.06)
    await session.handle({"type": "prompt", "voicePrompt": "Zweite Frage", "last": True})
    await wait_reply(session)
    users = [t.text for t in session.history if t.role == "user"]
    assert users == ["Erste Frage", "Zweite Frage"]
    assert session.history[-1].text == "Neue Antwort."


@pytest.mark.asyncio
async def test_llm_failure_speaks_fallback(store):
    class Broken:
        async def stream(self, *a, **k):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    session, rec = await make_session(Broken(), store)
    await session.handle({"type": "prompt", "voicePrompt": "Hallo", "last": True})
    await wait_reply(session)
    assert "Entschuldigung" in rec.spoken()


@pytest.mark.asyncio
async def test_returning_caller_prompt_mentions_memory(store):
    learner = store.get_learner("+4915112345678")
    learner.name, learner.level, learner.calls = "Anna", "A2", 3
    learner.weak_spots = ["auxiliary haben/sein"]
    store.save_learner(learner)
    session, _ = await make_session(FakeLLM([]), store)
    assert "Returning caller" in session.system and "auxiliary haben/sein" in session.system
    assert session.history[0].text.startswith("Hallo Anna")


@pytest.mark.asyncio
async def test_outbound_call_uses_to_number(store):
    rec = Recorder()
    session = RelaySession(send=rec, llm=FakeLLM([]), store=store)
    await session.handle({**SETUP, "direction": "outbound-api", "from": "+15550001111", "to": "+4930123456"})
    assert session.caller == "+4930123456"


# ---------------------------------------------------------------- provider message conversion
def _history():
    tc = ToolCall(id="t1", name="log_correction", arguments={"said": "a", "correct": "b", "category": "other"})
    return [
        Turn("assistant", text="Hallo! Wie heißt du?"),
        Turn("user", text="Ich heiße Anna"),
        Turn("assistant", text="Schön!", tool_calls=[tc]),
        Turn("tool", tool_results=[("t1", "logged")]),
        Turn("user", text="[EVENT] The caller pressed 1"),
    ]


def test_anthropic_messages_alternate_and_start_with_user():
    msgs = AnthropicProvider._messages(_history())
    assert msgs[0]["role"] == "user"
    roles = [m["role"] for m in msgs]
    assert all(a != b for a, b in zip(roles, roles[1:]))
    last = msgs[-1]["content"]
    assert last[0]["type"] == "tool_result" and last[1]["type"] == "text"


def test_openai_messages_shape():
    msgs = OpenAIProvider._messages("SYS", _history())
    assert msgs[0] == {"role": "system", "content": "SYS"}
    assistant = msgs[3]
    assert assistant["tool_calls"][0]["function"]["name"] == "log_correction"
    assert msgs[4] == {"role": "tool", "tool_call_id": "t1", "content": "logged"}


@pytest.mark.asyncio
async def test_silence_timeout_reprompts_once(store):
    llm = FakeLLM([text("Bist du noch da?"), text("Zweite Nachfrage.")])
    session, rec = await make_session(llm, store, silence_timeout=0.04)
    await asyncio.sleep(0.14)
    await session.close()
    assert rec.spoken() == "Bist du noch da?"
    assert len(llm.calls) == 1
    assert "silent" in llm.calls[0][-1].text


def test_deepseek_provider_wiring(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-test")
    p = make_provider("deepseek", "claude-sonnet-5-5", "gpt-4.1-mini", 400)
    assert isinstance(p, OpenAIProvider)
    assert p.model == "deepseek-chat"
    assert str(p.client.base_url).startswith("https://api.deepseek.com")
    msgs = OpenAIProvider._messages("SYS", [Turn("assistant", tool_calls=[ToolCall("1", "switch_language", {"language": "en"})])])
    assert msgs[1]["content"] == ""


@pytest.mark.asyncio
async def test_hangup_without_end_call_populates_fallback_practise(store):
    saved = {}

    async def on_finish(lesson, caller, recap):
        saved.update(recap)

    llm = FakeLLM([
        text("Du bist nach Berlin gegangen!") + [
            tool("log_correction", said="habe gegangen", correct="bin gegangen", category="auxiliary haben/sein")
        ],
    ])
    session, _ = await make_session(llm, store, on_finish=on_finish)
    await session.handle({"type": "prompt", "voicePrompt": "Ich habe nach Berlin gegangen.", "last": True})
    await wait_reply(session)
    await session.close()
    assert "auxiliary haben/sein" in saved["practise"]
    assert "bin gegangen" in saved["practise"]
