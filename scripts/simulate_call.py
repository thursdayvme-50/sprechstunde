"""Chat with Lena in the terminal, pretending to be Twilio ConversationRelay.

Start the server first (uvicorn app.main:app --port 8080), then:

    python scripts/simulate_call.py --phone +4915112345678

Type what you would say. Commands: /1 /2 /3 /0 press keypad digits, /quit hangs up.
No Twilio account needed - only an LLM API key in .env.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import websockets


async def main(url: str, phone: str) -> None:
    async with websockets.connect(url) as ws:
        await ws.send(json.dumps({
            "type": "setup", "sessionId": "VXsim", "callSid": "CAsim", "from": phone,
            "to": "+15550001111", "direction": "inbound", "customParameters": {},
        }))
        print("Connected. (Lena's greeting is spoken by Twilio in a real call.)\n")

        async def reader() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "text":
                    print(msg["token"], end="\n\n" if msg.get("last") else "", flush=True)
                elif msg["type"] == "language":
                    print(f"  [switch language -> {msg.get('ttsLanguage')}]")
                elif msg["type"] == "end":
                    print("  [Lena hung up]")
                    return

        read_task = asyncio.create_task(reader())
        loop = asyncio.get_running_loop()
        while not read_task.done():
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line or line.strip() == "/quit":
                break
            line = line.strip()
            if not line:
                continue
            if line in {"/0", "/1", "/2", "/3"}:
                await ws.send(json.dumps({"type": "dtmf", "digit": line[1]}))
            else:
                await ws.send(json.dumps({"type": "prompt", "voicePrompt": line, "lang": "de-DE", "last": True}))
        read_task.cancel()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8080/ws")
    ap.add_argument("--phone", default="+4900000000", help="fake caller number (Lena remembers per number)")
    args = ap.parse_args()
    try:
        asyncio.run(main(args.url, args.phone))
    except KeyboardInterrupt:
        pass
