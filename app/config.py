"""Runtime configuration, read once from environment variables (.env supported)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Public base URL of this server, e.g. https://abc123.ngrok.app (no trailing slash).
    public_url: str = field(
        default_factory=lambda: (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8080").rstrip("/")
    )

    # Twilio
    twilio_account_sid: str = field(default_factory=lambda: os.getenv("TWILIO_ACCOUNT_SID", ""))
    twilio_auth_token: str = field(default_factory=lambda: os.getenv("TWILIO_AUTH_TOKEN", ""))
    twilio_phone_number: str = field(default_factory=lambda: os.getenv("TWILIO_PHONE_NUMBER", ""))
    validate_twilio_signature: bool = field(default_factory=lambda: _bool("VALIDATE_TWILIO_SIGNATURE", True))
    send_sms_recap: bool = field(default_factory=lambda: _bool("SEND_SMS_RECAP", True))

    # LLM
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "anthropic"))  # anthropic | openai | deepseek
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"))
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4.1-mini"))
    openai_base_url: str = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL", ""))
    deepseek_model: str = field(default_factory=lambda: os.getenv("DEEPSEEK_MODEL", "deepseek-chat"))
    max_tokens: int = field(default_factory=lambda: int(os.getenv("LLM_MAX_TOKENS", "400")))

    # Voice. Leave voices empty to use the provider's default voice for the language.
    tts_provider: str = field(default_factory=lambda: os.getenv("TTS_PROVIDER", "ElevenLabs"))
    voice_de: str = field(default_factory=lambda: os.getenv("VOICE_DE", ""))
    voice_en: str = field(default_factory=lambda: os.getenv("VOICE_EN", ""))
    transcription_provider: str = field(default_factory=lambda: os.getenv("TRANSCRIPTION_PROVIDER", "Deepgram"))
    interrupt_sensitivity: str = field(default_factory=lambda: os.getenv("INTERRUPT_SENSITIVITY", "medium"))
    welcome_greeting_interruptible: str = field(default_factory=lambda: os.getenv("WELCOME_GREETING_INTERRUPTIBLE", "speech"))
    silence_timeout_sec: float = field(default_factory=lambda: float(os.getenv("SILENCE_TIMEOUT_SEC", "20")))

    # Demo "call me" endpoint protection (judges enter this code on the landing page).
    demo_access_code: str = field(default_factory=lambda: os.getenv("DEMO_ACCESS_CODE", ""))
    # Every outbound demo call costs money, so cap them over a rolling 24 hours.
    demo_calls_per_number: int = field(default_factory=lambda: int(os.getenv("DEMO_CALLS_PER_NUMBER", "5")))
    demo_calls_per_day: int = field(default_factory=lambda: int(os.getenv("DEMO_CALLS_PER_DAY", "40")))
    demo_call_max_sec: int = field(default_factory=lambda: int(os.getenv("DEMO_CALL_MAX_SEC", "600")))

    # Storage
    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "sprechstunde.db"))

    @property
    def ws_url(self) -> str:
        base = self.public_url
        if base.startswith("https://"):
            return "wss://" + base[len("https://"):] + "/ws"
        if base.startswith("http://"):
            return "ws://" + base[len("http://"):] + "/ws"
        return base + "/ws"

    @property
    def twilio_configured(self) -> bool:
        return bool(self.twilio_account_sid and self.twilio_auth_token and self.twilio_phone_number)


settings = Settings()
