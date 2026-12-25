from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

from fastapi.testclient import TestClient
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
