from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from app.main import create_app
from app.store import Store

from .conftest import SETUP, FakeLLM, text, tool


class FakeTwilio:
    def __init__(self) -> None:
        self.calls_made: list[dict] = []
        self.sms: list[dict] = []
        self.calls = SimpleNamespace(create=self._call)
        self.messages = SimpleNamespace(create=self._sms)

    def _call(self, **kw):
        self.calls_made.append(kw)
        return SimpleNamespace(sid="CA123")

    def _sms(self, **kw):
        self.sms.append(kw)
        return SimpleNamespace(sid="SM123")


def client_for(cfg, llm=None, twilio=None):
    store = Store(cfg.db_path)
    return TestClient(create_app(cfg, llm=llm or FakeLLM([]), store=store, twilio_client=twilio)), store


def test_twiml_contains_conversation_relay(cfg):
    client, _ = client_for(cfg)
    r = client.post("/twiml", data={"From": "+4915112345678", "To": "+15550001111", "Direction": "inbound"})
    assert r.status_code == 200
    body = r.text
    assert 'url="wss://example.ngrok.app/ws"' in body
    assert 'language="de-DE"' in body and 'dtmfDetection="true"' in body
    assert '<Language code="en-US"' in body
    assert "Lena" in body


def test_twiml_rejects_bad_signature(cfg):
    client, _ = client_for(replace(cfg, validate_twilio_signature=True))
    r = client.post("/twiml", data={"From": "+49"}, headers={"X-Twilio-Signature": "nope"})
    assert r.status_code == 403


def test_twiml_accepts_valid_signature(cfg):
    cfg = replace(cfg, validate_twilio_signature=True)
    client, _ = client_for(cfg)
    params = {"From": "+4915112345678", "To": "+15550001111", "Direction": "inbound"}
    sig = RequestValidator(cfg.twilio_auth_token).compute_signature(cfg.public_url + "/twiml", params)
    r = client.post("/twiml", data=params, headers={"X-Twilio-Signature": sig})
    assert r.status_code == 200


def test_call_me_requires_code_and_valid_number(cfg):
    tw = FakeTwilio()
    client, _ = client_for(cfg, twilio=tw)
    assert client.post("/api/call", json={"to": "+4915112345678", "code": "wrong"}).status_code == 403
    assert client.post("/api/call", json={"to": "015112345678", "code": "judge-2027"}).status_code == 400
    r = client.post("/api/call", json={"to": "+49 151 12345678", "code": "judge-2027"})
    assert r.status_code == 200
    assert tw.calls_made[0]["to"] == "+4915112345678"
    assert tw.calls_made[0]["url"] == "https://example.ngrok.app/twiml"


def test_websocket_full_call_sends_recap_sms(cfg):
    tw = FakeTwilio()
    llm = FakeLLM([
        text("Tschüss!") + [tool("end_call", praise="Great", practise="Dativ")],
    ])
    client, store = client_for(cfg, llm=llm, twilio=tw)
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps(SETUP))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Ich muss los.", "last": True}))
        received = []
        while True:
            msg = json.loads(ws.receive_text())
            received.append(msg)
            if msg["type"] == "end":
                break
    assert any(m.get("token") == "Tschüss!" for m in received)
    assert tw.sms and tw.sms[0]["to"] == "+4915112345678"
    url = tw.sms[0]["body"].split("recap: ")[1].split(" ")[0]
    page = client.get(url.replace("https://example.ngrok.app", ""))
    assert page.status_code == 200 and "Dativ" in page.text


def test_landing_and_health(cfg):
    client, _ = client_for(cfg)
    assert client.get("/health").json() == {"status": "ok"}
    assert "+15550001111" in client.get("/").text


def test_twiml_language_and_interrupt_attributes(cfg):
    client, _ = client_for(cfg)
    r = client.post("/twiml", data={"From": "+4915112345678", "To": "+15550001111", "Direction": "inbound"})
    assert r.status_code == 200
    body = r.text
    assert 'welcomeGreetingInterruptible="speech"' in body
    assert 'interruptSensitivity="medium"' in body
    assert 'transcriptionProvider="Deepgram"' in body
    assert 'speechModel="nova-3-general"' in body


def test_recap_latest_fallback_without_sms(cfg):
    llm = FakeLLM([text("Bis bald!") + [tool("end_call", praise="Gut", practise="Artikel")]])
    client, _ = client_for(replace(cfg, send_sms_recap=False), llm=llm, twilio=FakeTwilio())
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps(SETUP))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Tschüss", "last": True}))
        while json.loads(ws.receive_text())["type"] != "end":
            pass
    assert client.post("/api/recap-latest", json={"to": "+4915112345678", "code": "wrong"}).status_code == 403
    r = client.post("/api/recap-latest", json={"to": "+4915112345678", "code": "judge-2027"})
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("/recap/")
    assert client.get(url).status_code == 200


def test_call_me_limit_per_number(cfg):
    tw = FakeTwilio()
    client, _ = client_for(replace(cfg, demo_calls_per_number=2), twilio=tw)
    body = {"to": "+4915112345678", "code": "judge-2027"}
    assert [client.post("/api/call", json=body).status_code for _ in range(3)] == [200, 200, 429]
    # The same number written differently shares the limit; another number has its own.
    assert client.post("/api/call", json={**body, "to": "+49 1511 2345678"}).status_code == 429
    assert client.post("/api/call", json={**body, "to": "+4915199999999"}).status_code == 200
    assert len(tw.calls_made) == 3
    assert tw.calls_made[0]["time_limit"] == 600


def test_call_me_limit_per_day_survives_restart(cfg):
    cfg = replace(cfg, demo_calls_per_day=2)
    client, _ = client_for(cfg, twilio=FakeTwilio())
    for n in (1, 2):
        assert client.post("/api/call", json={"to": f"+491511234567{n}", "code": "judge-2027"}).status_code == 200
    again, _ = client_for(cfg, twilio=FakeTwilio())
    r = again.post("/api/call", json={"to": "+4915112345673", "code": "judge-2027"})
    assert r.status_code == 429 and "+15550001111" in r.json()["detail"]


def test_call_limit_window_expires(cfg):
    client, store = client_for(replace(cfg, demo_calls_per_number=1), twilio=FakeTwilio())
    body = {"to": "+4915112345678", "code": "judge-2027"}
    assert client.post("/api/call", json=body).status_code == 200
    assert client.post("/api/call", json=body).status_code == 429
    store._db.execute("UPDATE demo_calls SET created = created - 86401")
    assert client.post("/api/call", json=body).status_code == 200


def test_failed_or_rejected_calls_do_not_use_the_limit(cfg):
    class Broken(FakeTwilio):
        def _call(self, **kw):
            raise RuntimeError("unverified number")

    cfg = replace(cfg, demo_calls_per_number=1)
    body = {"to": "+4915112345678", "code": "judge-2027"}
    broken, _ = client_for(cfg, twilio=Broken())
    assert broken.post("/api/call", json=body).status_code == 502
    assert broken.post("/api/call", json={**body, "code": "wrong"}).status_code == 403
    working, _ = client_for(cfg, twilio=FakeTwilio())
    assert working.post("/api/call", json=body).status_code == 200


def test_parallel_requests_cannot_exceed_the_limit(cfg):
    from concurrent.futures import ThreadPoolExecutor

    store = Store(cfg.db_path)
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: store.reserve_demo_call("+4915112345678", 5, 40)[0], range(40)))
    assert sum(r is not None for r in got) == 5


def test_websocket_rejects_fake_calls(cfg):
    tw = FakeTwilio()
    llm = FakeLLM([text("Tschüss!") + [tool("end_call", praise="x", practise="y")]])
    client, _ = client_for(replace(cfg, validate_twilio_signature=True), llm=llm, twilio=tw)
    wrong = RequestValidator("another-token").compute_signature("wss://example.ngrok.app/ws", {})
    for headers in ({}, {"X-Twilio-Signature": "nope"}, {"X-Twilio-Signature": wrong}):
        with pytest.raises(WebSocketDisconnect) as err:
            with client.websocket_connect("/ws", headers=headers) as ws:
                ws.send_text(json.dumps(SETUP))
                ws.receive_text()
        assert err.value.code == 1008
    assert not tw.sms and not llm.calls


def test_websocket_rejects_when_auth_token_is_missing(cfg):
    client, _ = client_for(replace(cfg, validate_twilio_signature=True, twilio_auth_token=""), twilio=FakeTwilio())
    sig = RequestValidator("").compute_signature("wss://example.ngrok.app/ws", {})
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"X-Twilio-Signature": sig}):
            pass


@pytest.mark.parametrize("url", ["wss://example.ngrok.app/ws", "wss://example.ngrok.app/ws/", "https://example.ngrok.app/ws"])
def test_websocket_accepts_signed_twilio_call(cfg, url):
    cfg = replace(cfg, validate_twilio_signature=True)
    client, _ = client_for(cfg, llm=FakeLLM([text("Hallo!")]), twilio=FakeTwilio())
    sig = RequestValidator(cfg.twilio_auth_token).compute_signature(url, {})
    with client.websocket_connect("/ws", headers={"X-Twilio-Signature": sig}) as ws:
        ws.send_text(json.dumps(SETUP))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "Hallo", "last": True}))
        assert json.loads(ws.receive_text())["token"] == "Hallo!"
