"""Dashboard sessions for people who signed in through the company (OIDC).

The browser holds a random 256-bit session token in a Secure, HttpOnly, SameSite=Strict
cookie. The database table `oidc_sessions` keeps only the token's SHA-256, the person's
identity and role, and when the session was made and ends, so sessions survive a restart and
a copy of the database cannot be used to sign in. No ID or access token is kept.

The CSRF token is derived from the session token (a SHA-256 under its own label), so it needs
no storage, is the same for the whole session, and reveals nothing about the session token.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.event_engine.roles import Role
from core.event_engine.store import OperationsStore

MAX_SESSIONS = 10_000
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class Session:
    user_id: str
    role: Role
    subject: str
    display_name: str | None
    expires: float  # Unix time


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(unix: float) -> str:
    # One fixed format, so the text sorts like the time it stands for.
    return datetime.fromtimestamp(int(unix), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unix(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()


def csrf_token_for(token: str) -> str:
    return hashlib.sha256(b"spindlesage-csrf:" + token.encode("utf-8")).hexdigest()


def csrf_matches(token: str, sent: str | None) -> bool:
    return bool(sent) and hmac.compare_digest(sent, csrf_token_for(token))


class SessionStore:
    def __init__(
        self,
        store: OperationsStore,
        lifetime_s: float,
        clock: Callable[[], float] = time.time,
    ):
        self.store = store
        self.lifetime_s = lifetime_s
        self.clock = clock

    def create(
        self, user_id: str, role: Role, subject: str, display_name: str | None
    ) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        session = Session(user_id, role, subject, display_name, int(now + self.lifetime_s))
        with self.store.transaction() as conn:
            self._delete_expired(conn, now)
            (count,) = conn.execute("SELECT COUNT(*) FROM oidc_sessions").fetchone()
            if count >= MAX_SESSIONS:
                # Drop the oldest rather than refuse a real person.
                conn.execute(
                    "DELETE FROM oidc_sessions WHERE token_sha256 IN (SELECT token_sha256 "
                    "FROM oidc_sessions ORDER BY expires_at LIMIT ?)",
                    (count - MAX_SESSIONS + 1,),
                )
            conn.execute(
                "INSERT INTO oidc_sessions (token_sha256, user_id, role, subject, display_name,"
                " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_digest(token), user_id, role.value, subject, display_name, _iso(now),
                 _iso(session.expires)),
            )  # fmt: skip
        return token, session

    def get(self, token: str | None) -> Session | None:
        if not token:
            return None
        key = _digest(token)
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT user_id, role, subject, display_name, expires_at FROM oidc_sessions"
                " WHERE token_sha256 = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            expires = _unix(row["expires_at"])
            if expires <= self.clock():
                conn.execute("DELETE FROM oidc_sessions WHERE token_sha256 = ?", (key,))
                return None
        try:
            role = Role(row["role"])
        except ValueError:
            return None
        return Session(row["user_id"], role, row["subject"], row["display_name"], expires)

    def end(self, token: str | None) -> Session | None:
        session = self.get(token)
        if session is not None:
            with self.store.transaction() as conn:
                conn.execute("DELETE FROM oidc_sessions WHERE token_sha256 = ?", (_digest(token),))
        return session

    def delete_expired(self) -> int:
        with self.store.transaction() as conn:
            return self._delete_expired(conn, self.clock())

    def __len__(self) -> int:
        with self.store.transaction() as conn:
            self._delete_expired(conn, self.clock())
            return conn.execute("SELECT COUNT(*) FROM oidc_sessions").fetchone()[0]

    @staticmethod
    def _delete_expired(conn, now: float) -> int:
        deleted = conn.execute("DELETE FROM oidc_sessions WHERE expires_at <= ?", (_iso(now),))
        return deleted.rowcount
