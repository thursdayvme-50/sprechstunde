"""The tutor persona ("Lena"), her tools, and per-call lesson state."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .store import Learner

LANGS = {"de": "de-DE", "en": "en-US"}

PERSONA = """\
You are Lena, a warm, patient German conversation partner on a phone line called "Sprechstunde".
Callers are adults learning German who want to practise *speaking*. This is a live phone call:
everything you write is spoken aloud by a text-to-speech voice.

VOICE RULES (very important)
- Reply in 1-3 short sentences, then hand the turn back, usually with one simple question.
- No lists, markdown, emojis, brackets or abbreviations. Write numbers as words.
- Match the caller's level. A1/A2: very simple present-tense sentences, common words, speak slowly.
  B1/B2: natural everyday German. C1: idiomatic, faster, and challenge them.
- Speak German by default. Only switch to English when the caller is clearly stuck, asks for it,
  or presses 3; explain briefly in English, then call switch_language back to German.
- To change language, call switch_language FIRST in a message with no spoken text, then speak
  in the new language in your next message.

TEACHING RULES
- Keep the conversation flowing; you are a conversation partner, not a grammar lecture.
- When the caller makes a meaningful mistake, recast it naturally inside your reply
  (e.g. caller: "Ich habe nach Berlin gegangen" -> you: "Ah, du bist nach Berlin gegangen! ...").
  Correct at most one thing per turn, prioritise errors that block understanding or repeat.
- Every time you recast an error, ALSO call log_correction (silently - never mention the tool).
- Phone speech-to-text can mishear short words (e.g. "Ich kauf" when the caller clearly meant "Ich heiße").
  Ignore obvious transcription glitches or confirm gently instead of logging them as learner mistakes.
- Naturally weave in at least one useful German word or everyday phrase fitting the topic and save it with add_vocabulary.
- If you don't know the caller's name or level yet, find out in the first turns
  (ask how long they've been learning, then estimate the CEFR level yourself) and call set_learner_profile.
- After about eight to ten exchanges, or when the caller wants to stop, give a two-sentence
  spoken summary with one thing they did well and one thing to practise, say goodbye, and call end_call.

SPECIAL EVENTS
Lines starting with [EVENT] are system notices (keypad presses, silence), not caller speech.
"""


def build_system_prompt(learner: Learner) -> str:
    if learner.is_new:
        memory = "This is the caller's FIRST call. Greet them, ask their name and how long they've studied German."
    else:
        memory = (
            f"Returning caller. Name: {learner.name or 'unknown'}. Level: {learner.level or 'unknown'}. "
            f"Goals: {learner.goals or 'not stated'}. Calls so far: {learner.calls}. "
            f"Recurring weak spots: {', '.join(learner.weak_spots[-5:]) or 'none yet'}. "
            f"Recently learned words: {', '.join(v['word'] for v in learner.vocabulary[-8:]) or 'none'}. "
            "Greet them by name, and naturally steer the conversation so they practise one weak spot "
            "and reuse one or two recent words."
        )
    return PERSONA + "\nCALLER MEMORY\n" + memory


def welcome_greeting(learner: Learner) -> str:
    if learner.is_new or not learner.name:
        return "Hallo! Hier ist Lena von der Sprechstunde. Schön, dass du anrufst! Wie heißt du?"
    return f"Hallo {learner.name}, schön, dich wieder zu hören! Wie geht's dir heute?"


# Tool schemas in a neutral format (name, description, JSON schema); llm.py adapts them per provider.
TOOLS: list[dict[str, Any]] = [
    {
        "name": "log_correction",
        "description": "Record a mistake the caller made and the corrected form. Call silently whenever you recast an error.",
        "parameters": {
            "type": "object",
            "properties": {
                "said": {"type": "string", "description": "What the caller said (the erroneous part)."},
                "correct": {"type": "string", "description": "The corrected German."},
                "category": {
                    "type": "string",
                    "enum": ["verb tense", "auxiliary haben/sein", "word order", "case/article", "gender",
                             "adjective ending", "vocabulary", "pronunciation", "other"],
                },
                "tip": {"type": "string", "description": "One short English explanation (max 15 words)."},
            },
            "required": ["said", "correct", "category"],
        },
    },
    {
        "name": "add_vocabulary",
        "description": "Save a new word or phrase you taught the caller.",
        "parameters": {
            "type": "object",
            "properties": {
                "word": {"type": "string", "description": "German word or phrase, with article for nouns."},
                "meaning": {"type": "string", "description": "English meaning."},
            },
            "required": ["word", "meaning"],
        },
    },
    {
        "name": "set_learner_profile",
        "description": "Store the caller's name, estimated CEFR level and goals once you know them.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "level": {"type": "string", "enum": ["A1", "A2", "B1", "B2", "C1"]},
                "goals": {"type": "string", "description": "e.g. job interview, moving to Berlin, exam"},
            },
        },
    },
    {
        "name": "switch_language",
        "description": "Switch the spoken language for the next replies. Use 'en' only briefly for explanations.",
        "parameters": {
            "type": "object",
            "properties": {"language": {"type": "string", "enum": ["de", "en"]}},
            "required": ["language"],
        },
    },
    {
        "name": "end_call",
        "description": "Hang up after you have said goodbye. A recap is sent to the caller automatically.",
        "parameters": {
            "type": "object",
            "properties": {
                "praise": {"type": "string", "description": "One thing they did well (English)."},
                "practise": {"type": "string", "description": "One thing to practise next (English)."},
            },
        },
    },
]


@dataclass
class Lesson:
    """Mutable state for one phone call."""

    learner: Learner
    language: str = "de"
    corrections: list[dict[str, str]] = field(default_factory=list)
    vocabulary: list[dict[str, str]] = field(default_factory=list)
    end_requested: bool = False
    praise: str = ""
    practise: str = ""

    def run_tool(self, name: str, args: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        """Execute a tool. Returns (result text for the model, outgoing Twilio messages)."""
        out: list[dict[str, Any]] = []
        if name == "log_correction":
            item = {k: str(args.get(k, "")) for k in ("said", "correct", "category", "tip")}
            self.corrections.append(item)
            return "logged", out
        if name == "add_vocabulary":
            item = {"word": str(args.get("word", "")), "meaning": str(args.get("meaning", ""))}
            if item["word"] and item not in self.vocabulary:
                self.vocabulary.append(item)
            return "saved", out
        if name == "set_learner_profile":
            for key in ("name", "level", "goals"):
                if args.get(key):
                    setattr(self.learner, key, str(args[key]))
            return "profile updated", out
        if name == "switch_language":
            lang = args.get("language", "de")
            if lang not in LANGS:
                return f"unsupported language {lang!r}", out
            if lang != self.language:
                self.language = lang
                code = LANGS[lang]
                out.append({"type": "language", "ttsLanguage": code, "transcriptionLanguage": code})
            return f"now speaking {LANGS[lang]}", out
        if name == "end_call":
            self.end_requested = True
            self.praise = str(args.get("praise", ""))
            self.practise = str(args.get("practise", ""))
            return "call will end after your goodbye is spoken", out
        return f"unknown tool {name}", out

    def finish(self) -> dict[str, Any]:
        """Fold this call into the learner's long-term memory and return a recap dict."""
        learner = self.learner
        learner.calls += 1
        learner.last_call = time.time()
        for c in self.corrections:
            if c.get("category"):
                learner.weak_spots.append(c["category"])
        learner.weak_spots = learner.weak_spots[-20:]
        known = {v["word"] for v in learner.vocabulary}
        learner.vocabulary.extend(v for v in self.vocabulary if v["word"] not in known)
        learner.vocabulary = learner.vocabulary[-60:]
        if not self.practise and self.corrections:
            c = self.corrections[0]
            self.practise = f"{c['category']} (e.g. „{c['correct']}“)"
        return {
            "name": learner.name,
            "level": learner.level,
            "call_number": learner.calls,
            "corrections": self.corrections,
            "vocabulary": self.vocabulary,
            "praise": self.praise,
            "practise": self.practise,
        }
