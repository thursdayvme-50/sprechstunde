# Devpost submission draft – Sprechstunde

**Track:** Track 1 – The Voice AI Agent
**Tagline:** A German conversation partner you can just call – she corrects you like a tutor and remembers you next time.

## Inspiration
Learners of German can read and write long before they can *speak*. Speaking practice needs another person, costs money,
and is scary. Apps train vocabulary on a screen, but the thing people actually struggle with – a real-time conversation,
on the phone, with no subtitles – is exactly what a phone line is for. I live in Berlin and teach German, and the most
common request I hear is "I just need someone to talk to who will gently fix my mistakes."

## What it does
Sprechstunde ("office hours") is a phone number. Call it and Lena answers in German.
- She finds out your name and level in the first minute and speaks at that level.
- When you make a mistake, she **recasts** it inside her answer ("Ah, du *bist* nach Berlin gegangen!") instead of lecturing,
  and silently logs it.
- Keypad shortcuts: 1 = slower, 2 = new topic, 3 = explain in English, 0 = finish.
- If you're stuck she briefly switches to English (ConversationRelay language switch), then back to German.
- After the call you get an SMS with a link to your recap: every correction, the category of mistake, and the new words. If international SMS is filtered by a carrier, callers can also click **Latest recap** right on the landing page with their number and access code.
- If the line goes silent, Lena gently checks in once in simple German without spamming.
- **She remembers you.** Next time she greets you by name and steers the conversation towards your recurring weak spot
  (e.g. *haben* vs. *sein* in the past tense) and reuses words you learned last time.

## How I built it
- **Twilio Programmable Voice + ConversationRelay** handle the phone call, speech-to-text (Deepgram, de-DE) and
  text-to-speech (ElevenLabs), with `<Language>` elements for German and English.
- A **FastAPI** server returns the TwiML (with a personalised `welcomeGreeting`) and runs the ConversationRelay WebSocket.
- LLM replies are **streamed token by token** to Twilio, so Lena starts speaking within the first sentence.
- **Tool calling** (`log_correction`, `add_vocabulary`, `set_learner_profile`, `switch_language`, `end_call`) turns
  the conversation into structured learning data without interrupting the dialogue.
- **Barge-in:** on an `interrupt` message the generation is cancelled and the conversation history is trimmed to what the
  caller actually heard (`utteranceUntilInterrupt`), so Lena never "remembers" saying things the caller didn't hear.
- **Privacy:** phone numbers are stored only as salted hashes; recaps live behind unguessable links.
- Works with Anthropic Claude, OpenAI, or DeepSeek (`deepseek-chat`) behind one streaming interface, with single-round silent tool handling so spoken recasts never trigger redundant follow-up turns; a full test suite runs the call logic against a scripted fake LLM.

## Challenges
- Making corrections feel natural on a phone call: one mistake per turn, recast not lecture, short spoken sentences.
- Interruptions: keeping the model's memory consistent with what was actually heard.
- Language switching mid-call without the wrong voice reading the wrong language.

## Accomplishments
- A real phone conversation in German that feels like talking to a patient tutor, not a menu.
- Persistent learner memory across calls with zero app install – it works on any phone, even a landline.

## What I learned
- **TTS-first prompt and tool-loop design:** Spoken turns must stay short (1–3 sentences), avoid markdown, and write numbers as words; silent logging tools (`log_correction`, `set_learner_profile`) must finish in the same round once text is already spoken so the model doesn't speak twice.
- **Barge-in memory consistency:** Truncating the assistant turn to `utteranceUntilInterrupt` keeps Lena's memory aligned with what the caller actually heard.
- **Mid-call language switching:** Both STT (`transcriptionProvider` on `<Language>`) and TTS (`language` WebSocket message) need explicit German/English pairs so English explanations are recognized and spoken cleanly before returning to German.
- **Real-world telephony fallbacks:** A one-shot silence reprompt keeps dead lines from looping, and a landing-page recap lookup ensures judges always see the after-call summary even when international SMS delivery varies.

## Hackathon note
Built from scratch during the Twilio Voice AI Hackathon submission period (project started December 10, 2026).

## What's next
WhatsApp follow-ups with spaced-repetition of your own mistakes, scheduled practice calls ("Lena calls you every
morning at 8"), more languages, and exam simulation for telc/Goethe oral exams.

## Built with
twilio, conversationrelay, python, fastapi, websockets, anthropic-claude, openai, deepseek, deepgram, elevenlabs, sqlite, docker

## Testing instructions
Call **+1 570 376 8002**, or open **https://YOUR-APP/** and enter your phone number + access code **YOUR-ACCESS-CODE** to receive a call (fill the code in on Devpost only, never in this repository).
Try: "Gestern ich habe nach Berlin gegangen." Press 3 for an English explanation, 0 to finish and get the recap SMS (or click **Latest recap** on the landing page with the same number and access code).
