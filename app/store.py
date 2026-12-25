"""Tiny SQLite store for learner memory and call recaps.

Phone numbers are never stored in clear text: we key learners by a salted hash,
so the database can't be used to look up who called.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

_SALT = os.getenv("PHONE_HASH_SALT", "sprechstunde-dev-salt")


def phone_key(phone: str) -> str:
    return hashlib.sha256((_SALT + (phone or "anonymous")).encode()).hexdigest()[:32]


@dataclass
class Learner:
    key: str
    name: str = ""
    level: str = ""  # CEFR: A1..C1
    goals: str = ""
    weak_spots: list[str] = field(default_factory=list)  # recurring error categories
    vocabulary: list[dict[str, str]] = field(default_factory=list)
    calls: int = 0
    last_call: float = 0.0

    @property
    def is_new(self) -> bool:
        return self.calls == 0


class Store:
    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS learners (
                key TEXT PRIMARY KEY, data TEXT NOT NULL)"""
        )
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS recaps (
                token TEXT PRIMARY KEY, learner_key TEXT, created REAL, data TEXT NOT NULL)"""
        )
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS demo_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, created REAL NOT NULL)"""
        )
        self._db.commit()

    # ---- demo call limits -----------------------------------------------
    def reserve_demo_call(self, phone: str, per_number: int, per_day: int) -> tuple[int | None, str]:
        """Claim one outbound demo call. Returns (reservation id, "") or (None, reason).

        Checking and claiming happen under one lock, so parallel requests can't exceed a limit.
        """
        key, now = phone_key(phone), time.time()
        with self._lock:
            self._db.execute("DELETE FROM demo_calls WHERE created < ?", (now - 86400,))
            total = self._db.execute("SELECT COUNT(*) FROM demo_calls").fetchone()[0]
            mine = self._db.execute("SELECT COUNT(*) FROM demo_calls WHERE key=?", (key,)).fetchone()[0]
            reason = "number" if mine >= per_number else "day" if total >= per_day else ""
            rowid = None
            if not reason:
                rowid = self._db.execute("INSERT INTO demo_calls(key, created) VALUES(?, ?)", (key, now)).lastrowid
            self._db.commit()
        return rowid, reason

    def release_demo_call(self, reservation: int) -> None:
        """Give a claim back when the call could not be started."""
        with self._lock:
            self._db.execute("DELETE FROM demo_calls WHERE id=?", (reservation,))
            self._db.commit()

    # ---- learners -------------------------------------------------------
    def get_learner(self, phone: str) -> Learner:
        key = phone_key(phone)
        with self._lock:
            row = self._db.execute("SELECT data FROM learners WHERE key=?", (key,)).fetchone()
        if not row:
            return Learner(key=key)
        data = json.loads(row[0])
        allowed = set(Learner.__dataclass_fields__) - {"key"}
        return Learner(key=key, **{k: v for k, v in data.items() if k in allowed})

    def save_learner(self, learner: Learner) -> None:
        data = {k: v for k, v in learner.__dict__.items() if k != "key"}
        with self._lock:
            self._db.execute(
                "INSERT INTO learners(key, data) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET data=excluded.data",
                (learner.key, json.dumps(data, ensure_ascii=False)),
            )
            self._db.commit()

    # ---- recaps ---------------------------------------------------------
    def save_recap(self, learner_key: str, recap: dict[str, Any]) -> str:
        token = secrets.token_urlsafe(9)
        with self._lock:
            self._db.execute(
                "INSERT INTO recaps(token, learner_key, created, data) VALUES(?, ?, ?, ?)",
                (token, learner_key, time.time(), json.dumps(recap, ensure_ascii=False)),
            )
            self._db.commit()
        return token

    def get_recap(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM recaps WHERE token=?", (token,)).fetchone()
        return json.loads(row[0]) if row else None

    def get_latest_recap_token(self, phone: str) -> str | None:
        key = phone_key(phone)
        with self._lock:
            row = self._db.execute(
                "SELECT token FROM recaps WHERE learner_key=? ORDER BY created DESC LIMIT 1", (key,)
            ).fetchone()
        return row[0] if row else None
