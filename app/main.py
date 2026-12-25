"""HTTP + WebSocket entry points.

POST /twiml          Twilio voice webhook -> TwiML that connects the call to ConversationRelay
WS   /ws             ConversationRelay WebSocket (one per call)
POST /connect-action Called by Twilio after the relay session ends
POST /api/call       Demo: Lena calls a judge's phone (protected by DEMO_ACCESS_CODE and daily limits)
GET  /recap/{token}  After-call recap page (linked from the SMS)
GET  /               Landing page with a "call me" form
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from typing import Any
from xml.sax.saxutils import quoteattr

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from .config import Settings, settings as default_settings
from .llm import LLMProvider, make_provider
from .recap import html_page, sms_text
from .relay import RelaySession
from .store import Store
from .tutor import Lesson, welcome_greeting

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("twilio.http_client").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)
log = logging.getLogger("sprechstunde")


def build_twiml(cfg: Settings, greeting: str) -> str:
    def lang(code: str, voice: str) -> str:
        voice_attr = f" voice={quoteattr(voice)}" if voice else ""
        return (
            f"      <Language code={quoteattr(code)} ttsProvider={quoteattr(cfg.tts_provider)}"
            f' transcriptionProvider={quoteattr(cfg.transcription_provider)} speechModel="nova-3-general"{voice_attr}/>\n'
        )

    voice_attr = f" voice={quoteattr(cfg.voice_de)}" if cfg.voice_de else ""
    sens_attr = f" interruptSensitivity={quoteattr(cfg.interrupt_sensitivity)}" if cfg.interrupt_sensitivity else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
        f"  <Connect action={quoteattr(cfg.public_url + '/connect-action')}>\n"
        f"    <ConversationRelay url={quoteattr(cfg.ws_url)}\n"
        f"      welcomeGreeting={quoteattr(greeting)}\n"
        f"      welcomeGreetingInterruptible={quoteattr(cfg.welcome_greeting_interruptible)}\n"
        '      language="de-DE"\n'
        f"      ttsProvider={quoteattr(cfg.tts_provider)}{voice_attr}\n"
        f'      transcriptionProvider={quoteattr(cfg.transcription_provider)} speechModel="nova-3-general"\n'
        f'      interruptible="any"{sens_attr} dtmfDetection="true" elevenlabsTextNormalization="on"\n'
        '      hints="Sprechstunde,Lena,Ich heiße,Deutsch,Berlin">\n'
        + lang("de-DE", cfg.voice_de)
        + lang("en-US", cfg.voice_en)
        + "    </ConversationRelay>\n  </Connect>\n</Response>\n"
    )


class CallRequest(BaseModel):
    to: str
    code: str = ""


def create_app(cfg: Settings | None = None, llm: LLMProvider | None = None, store: Store | None = None,
               twilio_client: Any | None = None) -> FastAPI:
    cfg = cfg or default_settings
    store = store or Store(cfg.db_path)
    app = FastAPI(title="Sprechstunde")
    state: dict[str, Any] = {"llm": llm, "twilio": twilio_client}

    def get_llm() -> LLMProvider:
        if state["llm"] is None:
            state["llm"] = make_provider(
                cfg.llm_provider,
                cfg.anthropic_model,
                cfg.openai_model,
                cfg.max_tokens,
                cfg.openai_base_url,
                cfg.deepseek_model,
            )
        return state["llm"]

    def get_twilio() -> Any | None:
        if state["twilio"] is None and cfg.twilio_configured:
            from twilio.rest import Client

            state["twilio"] = Client(cfg.twilio_account_sid, cfg.twilio_auth_token)
        return state["twilio"]

    async def check_signature(request: Request) -> dict[str, str]:
        form = {k: str(v) for k, v in (await request.form()).items()}
        if cfg.validate_twilio_signature:
            from twilio.request_validator import RequestValidator

            url = cfg.public_url + request.url.path + (f"?{request.url.query}" if request.url.query else "")
            sig = request.headers.get("X-Twilio-Signature", "")
            if not RequestValidator(cfg.twilio_auth_token).validate(url, form, sig):
                raise HTTPException(status_code=403, detail="invalid Twilio signature")
        return form

    def ws_signature_ok(ws: WebSocket) -> bool:
        """Twilio signs the WebSocket handshake with the URL from our TwiML and no parameters.

        Without this check anyone could fake a call: spend LLM credit and text recaps to any number.
        """
        if not cfg.validate_twilio_signature:
            return True
        sig = ws.headers.get("X-Twilio-Signature", "")
        if not (cfg.twilio_auth_token and sig):
            return False
        from twilio.request_validator import RequestValidator

        validator = RequestValidator(cfg.twilio_auth_token)
        # Same endpoint, written the ways a proxy or Twilio may write it.
        base = cfg.ws_url
        urls = [base, base + "/", base.replace("wss://", "https://", 1), base.replace("wss://", "https://", 1) + "/"]
        return any(validator.validate(url, {}, sig) for url in urls)

    async def send_recap(lesson: Lesson, caller: str, recap: dict[str, Any]) -> None:
        token = store.save_recap(lesson.learner.key, recap)
        url = f"{cfg.public_url}/recap/{token}"
        log.info("recap ready: %s", url)
        client = get_twilio()
        if not (cfg.send_sms_recap and client and caller):
            return
        try:
            await asyncio.to_thread(
                client.messages.create, to=caller, from_=cfg.twilio_phone_number, body=sms_text(recap, url)
            )
        except Exception as exc:  # trial accounts can only text verified numbers, etc.
            log.warning("SMS recap not sent: %s", exc)

    # ------------------------------------------------------------------ routes
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/twiml")
    async def twiml(request: Request) -> Response:
        form = await check_signature(request)
        outbound = form.get("Direction", "inbound").startswith("outbound")
        caller = form.get("To" if outbound else "From", "")
        greeting = welcome_greeting(store.get_learner(caller))
        return Response(build_twiml(cfg, greeting), media_type="application/xml")

    @app.post("/connect-action")
    async def connect_action(request: Request) -> Response:
        form = await check_signature(request)
        log.info("session ended: status=%s handoff=%s", form.get("SessionStatus"), form.get("HandoffData"))
        return Response('<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>',
                        media_type="application/xml")

    @app.websocket("/ws")
    async def relay_ws(ws: WebSocket) -> None:
        if not ws_signature_ok(ws):
            log.warning("rejected WebSocket without a valid Twilio signature (expected URL %s)", cfg.ws_url)
            await ws.close(code=1008)
            return
        await ws.accept()

        async def send(msg: dict[str, Any]) -> None:
            await ws.send_text(json.dumps(msg, ensure_ascii=False))

        session = RelaySession(
            send=send, llm=get_llm(), store=store, on_finish=send_recap, silence_timeout=cfg.silence_timeout_sec
        )
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                await session.handle(msg)
        except WebSocketDisconnect:
            pass
        finally:
            await session.close()

    def validate_demo_number(req: CallRequest) -> str:
        if not cfg.demo_access_code or not hmac.compare_digest(req.code, cfg.demo_access_code):
            raise HTTPException(status_code=403, detail="wrong access code")
        to = req.to.strip().replace(" ", "")
        if not (to.startswith("+") and to[1:].isdigit() and 8 <= len(to) <= 16):
            raise HTTPException(status_code=400, detail="use international format, e.g. +4915112345678")
        return to

    @app.post("/api/call")
    async def call_me(req: CallRequest) -> dict[str, str]:
        to = validate_demo_number(req)
        client = get_twilio()
        if client is None:
            raise HTTPException(status_code=503, detail="Twilio is not configured")
        reservation, reason = store.reserve_demo_call(to, cfg.demo_calls_per_number, cfg.demo_calls_per_day)
        if reservation is None:
            who = "this number" if reason == "number" else "the demo"
            raise HTTPException(
                status_code=429,
                detail=f"Daily call limit reached for {who}. Please dial {cfg.twilio_phone_number} instead.",
            )
        try:
            call = await asyncio.to_thread(
                client.calls.create, to=to, from_=cfg.twilio_phone_number, url=f"{cfg.public_url}/twiml",
                time_limit=cfg.demo_call_max_sec,
            )
        except Exception as exc:
            store.release_demo_call(reservation)
            log.warning("demo call not started: %s", exc)
            raise HTTPException(
                status_code=502, detail="The call could not be started. Please check the number and try again."
            ) from exc
        return {"status": "calling", "sid": call.sid}

    @app.post("/api/recap-latest")
    async def latest_recap(req: CallRequest) -> dict[str, str]:
        to = validate_demo_number(req)
        token = store.get_latest_recap_token(to)
        return {"url": f"/recap/{token}" if token else ""}

    @app.get("/recap/{token}", response_class=HTMLResponse)
    async def recap_page(token: str) -> str:
        recap = store.get_recap(token)
        if recap is None:
            raise HTTPException(status_code=404, detail="recap not found")
        return html_page(recap)

    @app.get("/", response_class=HTMLResponse)
    async def landing() -> str:
        number = cfg.twilio_phone_number or "(number not configured)"
        return LANDING.replace("{{NUMBER}}", number)

    return app


LANDING = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sprechstunde – call Lena</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>☎️</text></svg>">
<style>
*{box-sizing:border-box}body{font-family:system-ui,-apple-system,sans-serif;max-width:680px;margin:2.5rem auto;padding:0 1.25rem;line-height:1.55;color:#18181b;background:#f8fafc}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:1.75rem;box-shadow:0 4px 18px rgba(15,23,42,.05)}
h1{margin:.1rem 0 .4rem;font-size:2rem}h2{font-size:1.1rem;margin:1.5rem 0 .6rem}
.sub{color:#475569;margin-top:0}.num-box{display:flex;align-items:center;gap:.6rem;background:#eff6ff;border:1px solid #bfdbfe;border-radius:12px;padding:.75rem 1rem;margin:1rem 0}
.num{font-size:1.5rem;font-weight:700;color:#1d4ed8;text-decoration:none}
form{display:flex;flex-wrap:wrap;gap:.55rem}input,button{font:inherit;padding:.65rem .85rem;border-radius:10px;border:1px solid #cbd5e1}
input{flex:1 1 160px}button{background:#1d4ed8;color:#fff;border:0;font-weight:600;cursor:pointer}
button#recapBtn{background:#e2e8f0;color:#0f172a}#out{min-height:1.4rem;margin:.7rem 0 0;font-weight:500}
.keys{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:.8rem}.key{background:#f1f5f9;border:1px solid #e2e8f0;border-radius:8px;padding:.25rem .6rem;font-size:.88rem;color:#334155}
.tip{margin-top:1rem;padding:.75rem 1rem;border-left:4px solid #7c3aed;background:#f5f3ff;border-radius:8px;font-size:.92rem;color:#3b0764}
</style></head><body><div class="card">
<h1>Sprechstunde ☎️</h1>
<p class="sub">Practise speaking German on a real phone call with Lena, an AI conversation partner who adapts to your level, corrects you naturally, and remembers you next time.</p>
<div class="num-box"><span>Call:</span><a class="num" href="tel:{{NUMBER}}">{{NUMBER}}</a></div>
<h2>Or let Lena call you</h2>
<form id="f"><input id="to" placeholder="+4915112345678" required><input id="code" placeholder="access code" required>
<button>Call me</button><button type="button" id="recapBtn">Latest recap</button></form>
<p id="out"></p>
<div class="keys">
<span class="key"><b>1</b> slower &amp; simpler</span>
<span class="key"><b>2</b> new topic</span>
<span class="key"><b>3</b> explain in English</span>
<span class="key"><b>0</b> finish &amp; recap</span>
</div>
<div class="tip"><b>Try saying:</b> „Gestern ich habe nach Berlin gegangen.“ — Lena recasts it naturally. Press <b>3</b> for an English explanation, or hang up and click <b>Latest recap</b>.</div>
</div>
<script>
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const out=document.getElementById('out');out.textContent='Calling…';
try{const r=await fetch('/api/call',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({to:document.getElementById('to').value,code:document.getElementById('code').value})});
const j=await r.json();out.textContent=r.ok?'Calling you now!':(j.detail||'Error');}catch(err){out.textContent='Error';}};
document.getElementById('recapBtn').onclick=async()=>{const out=document.getElementById('out');out.textContent='Looking up recap…';
try{const r=await fetch('/api/recap-latest',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({to:document.getElementById('to').value,code:document.getElementById('code').value})});
const j=await r.json();if(!r.ok){out.textContent=j.detail||'Error';return;}
if(!j.url){out.textContent='No recap found for this number yet';return;}
const a=document.createElement('a');a.href=j.url;a.textContent='Open your call recap';out.replaceChildren(a);}catch(err){out.textContent='Error';}};
</script></body></html>"""

app = create_app()
