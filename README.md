# Sprechstunde ☎️ – practise German on a real phone call

Call a phone number and talk German with **Lena**, an AI conversation partner who

- **adapts to your level** (A1–C1) and speaks slower/simpler on request,
- **corrects you like a good tutor** – by recasting your sentence naturally, one mistake at a time, without breaking the flow,
- **remembers you** – your name, level, recurring mistakes and new words carry over to the next call,
- switches to English for a quick explanation when you're stuck, then back to German,
- texts you a **recap link** after the call: every correction and every new word.

Built for the [Twilio Voice AI Hackathon](https://twilio.devpost.com) (Track 1: Voice AI Agent) with
**Twilio ConversationRelay** + an LLM with tool calling (Anthropic Claude or OpenAI).

## How it works

![Architecture](docs/architecture.svg)

```mermaid
sequenceDiagram
    participant C as Caller
    participant T as Twilio Voice + ConversationRelay
    participant S as Sprechstunde server (FastAPI)
    participant L as LLM (Claude / GPT)
    participant DB as Learner memory (SQLite)
    C->>T: dials the number
    T->>S: POST /twiml
    S->>DB: who is calling? (hashed number)
    S-->>T: <ConversationRelay> + personalised greeting
    T->>S: WebSocket /ws  setup
    loop each turn
        C->>T: speaks German
        T->>S: prompt (speech-to-text)
        S->>L: history + persona + tools (streaming)
        L-->>S: text tokens + tool calls (log_correction, add_vocabulary, ...)
        S-->>T: text tokens (streamed) / language switch
        T-->>C: text-to-speech
        C-->>T: barge-in
        T->>S: interrupt -> cancel generation, trim history to what was heard
    end
    L-->>S: end_call
    S->>DB: save progress
    S-->>T: end
    S->>C: SMS with recap link
```

| Piece | File |
|---|---|
| Twilio webhooks, WebSocket, "call me" API, recap page | `app/main.py` |
| One call: streaming, interruptions, keypad, tool loop, hang-up | `app/relay.py` |
| Lena's persona, tools, lesson state | `app/tutor.py` |
| Claude / OpenAI streaming adapters with tool calling | `app/llm.py` |
| Learner memory + recaps (phone numbers stored only as salted hashes) | `app/store.py` |

### Only real Twilio calls
Both the webhooks and the `/ws` handshake must carry a valid `X-Twilio-Signature`, so nobody can fake a call. If real calls
are rejected, check that `PUBLIC_URL` is exactly the address Twilio uses and that `TWILIO_AUTH_TOKEN` is current.
`VALIDATE_TWILIO_SIGNATURE=false` turns this off for local tests only.

### Call limits
"Call me" needs the access code and is capped over a rolling 24 hours: 5 calls per number and 40 in total, each up to
10 minutes. Change this with `DEMO_CALLS_PER_NUMBER`, `DEMO_CALLS_PER_DAY` and `DEMO_CALL_MAX_SEC`. Dialling Lena's
number directly is not limited.

### Keypad shortcuts during a call
`1` slower & simpler · `2` new topic · `3` explain the last correction in English · `0` finish & get recap

## Run it

**1. Install**
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in your keys
```

**2. Try Lena in the terminal first (no Twilio needed, only an LLM key)**
```bash
VALIDATE_TWILIO_SIGNATURE=false uvicorn app.main:app --port 8080
python scripts/simulate_call.py --phone +4900000001
```

**3. Connect a real phone number**
```bash
ngrok http 8080                       # copy the https URL into PUBLIC_URL in .env
uvicorn app.main:app --port 8080
```
In the Twilio Console → Phone Numbers → your number → *Voice Configuration*:
"A call comes in" → **Webhook** → `https://<your-ngrok>/twiml` (HTTP POST). Call the number.

> ConversationRelay isn't available on Twilio trial accounts – upgrade (the hackathon offers a $25 promo code).
> SMS recaps from a trial/US number may only reach verified numbers; the recap URL is always printed in the server log.

**4. Deploy** (any host that supports WebSockets: Fly.io, Render, Railway, Cloud Run)
```bash
docker build -t sprechstunde . && docker run -p 8080:8080 --env-file .env sprechstunde
```

## For judges
- Call the number on the landing page (`/`), or enter your number + the access code there and Lena calls you.
- Try making a mistake on purpose, e.g. *"Gestern ich habe nach Berlin gegangen."* Lena will recast it; press `3` for an English explanation.
- Hang up and call again – Lena greets you by name and works on your weak spot.

## Tests
```bash
pytest -q
```
The suite runs the full call logic against a scripted fake LLM: token streaming, tool round-trips, language switching,
barge-in, replacing a reply when the caller keeps talking, hang-up with recap SMS, Twilio signature validation.

## License
MIT – see [LICENSE](LICENSE).
