"""Who may use the app.

On your own computer (listening on 127.0.0.1 only) nothing changes: no sign-in. When it listens
on the network (a server), the web app needs the household password, set on the first visit, and
other programs use API keys (Settings → API keys) sent as ``Authorization: Bearer bk_…``.

- The password is stored as a salted hash (werkzeug), keys as a SHA-256: neither can be read back.
- Signed-in browsers must send ``X-Requested-With: budget`` with every change, which a page on
  another site can't do (CSRF). Key requests don't need it: no cookie is involved.
- A key can do everything the app can except manage keys, change the password or delete all data.
"""
from __future__ import annotations

import hashlib
import secrets as pysecrets
import threading
import time
from collections import defaultdict
from typing import Optional

from werkzeug.security import check_password_hash, generate_password_hash

PASSWORD_KEY = "login_password"
MIN_PASSWORD = 8
KEY_PREFIX = "bk_"
NOT_FOR_KEYS = ("/api/keys", "/api/login/password", "/api/wipe")


def password_set(con) -> bool:
    row = con.execute("SELECT value FROM settings WHERE key = ?", (PASSWORD_KEY,)).fetchone()
    return bool(row and row[0])


def set_password(con, password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters.")
    with con:
        con.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (PASSWORD_KEY, generate_password_hash(password)))


def check_password(con, password: str) -> bool:
    row = con.execute("SELECT value FROM settings WHERE key = ?", (PASSWORD_KEY,)).fetchone()
    return bool(row and row[0] and password and check_password_hash(row[0], password))


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def make_key(con, name: str) -> dict:
    name = " ".join((name or "").split())[:60]
    if not name:
        raise ValueError("Give the key a name, like the program that will use it.")
    key = KEY_PREFIX + pysecrets.token_urlsafe(32)
    with con:
        kid = con.execute("INSERT INTO api_keys(name, key_hash, prefix) VALUES (?, ?, ?)",
                          (name, _hash(key), key[:7])).lastrowid
    return {"id": kid, "name": name, "key": key}


def key_valid(con, key: str) -> bool:
    if not key.startswith(KEY_PREFIX):
        return False
    row = con.execute("SELECT id FROM api_keys WHERE key_hash = ?", (_hash(key),)).fetchone()
    if row:
        with con:
            con.execute("UPDATE api_keys SET last_used_at = datetime('now') WHERE id = ?", (row[0],))
    return bool(row)


def list_keys(con) -> list:
    return [dict(r) for r in con.execute(
        "SELECT id, name, prefix, created_at, last_used_at FROM api_keys ORDER BY id")]


def delete_key(con, kid: int) -> None:
    with con:
        con.execute("DELETE FROM api_keys WHERE id = ?", (kid,))


class Throttle:
    """At most ``limit`` failed sign-ins per address in ``window`` seconds."""

    def __init__(self, limit: int = 10, window: float = 600):
        self.limit, self.window = limit, window
        self._fails = defaultdict(list)
        self._lock = threading.Lock()

    def blocked(self, who: Optional[str]) -> bool:
        now = time.monotonic()
        with self._lock:
            self._fails[who] = [t for t in self._fails[who] if now - t < self.window]
            return len(self._fails[who]) >= self.limit

    def failed(self, who: Optional[str]) -> None:
        with self._lock:
            self._fails[who].append(time.monotonic())
