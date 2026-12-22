"""Phone alerts: messages wait in an outbox table and one worker thread sends them.

A message is stored in the same transaction as the alert it is about, so neither exists
without the other. Sending happens outside any transaction. Delivery is at least once: a
crash right after sending can cause a duplicate. Run one API process per database.

Messages only tell people to go and look. Nothing is ever received, so nobody can
acknowledge, approve or control anything from a phone.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from core.event_engine.leaks import camera_states
from core.event_engine.store import OperationsStore

log = logging.getLogger("spindlesage.notifications")

TICK_S = 2.0
FIRST_RETRY_S, MAX_RETRY_S = 5, 300
MAX_PER_HOUR = 20  # emergencies, tests and the summary are neither counted nor held
CAMERA_WAIT = timedelta(seconds=60)
FAILING_AFTER = timedelta(seconds=60)
HOUR, DAY = timedelta(hours=1), timedelta(hours=24)
SLOW_REPEAT_MIN = 30  # after the first hour

CAMERA_PROBLEMS = {
    "offline": "Camera offline",
    "view_blocked": "Camera view blocked",
    "no_video": "No video from the camera",
}


class SendError(Exception):
    """A message was not delivered. `category` is a fixed word, so it is safe to show and log.

    config: the settings are wrong, so a person has to correct them.
    retry_after_s: the service asked us to wait this long.
    """

    def __init__(self, category: str, config: bool = False, retry_after_s: int | None = None):
        super().__init__(category)
        self.category, self.config, self.retry_after_s = category, config, retry_after_s


class Outbox:
    """Off, and doing nothing, when there is no sender."""

    def __init__(
        self,
        store: OperationsStore,
        send: Callable[[str], None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        repeat_min: int = 5,
    ):
        self.store, self.clock = store, clock
        self._send = send
        self._repeat_min = repeat_min
        self._started = clock()
        self._paused_until: datetime | None = None
        self._worker_failed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return self._send is not None

    # -- adding messages --------------------------------------------------------

    def enqueue(
        self,
        conn: sqlite3.Connection,
        dedupe_key: str,
        *,
        kind: str,
        severity: str,
        now: datetime,
        machine_id: str | None = None,
        simulated: bool = False,
        subject_id: str | None = None,
    ) -> None:
        """Call inside the transaction that stores what the message is about."""
        if not self.enabled:
            return
        conn.execute(
            "INSERT OR IGNORE INTO notifications (id, dedupe_key, kind, machine_id, severity,"
            " simulated, subject_id, created_utc, status, next_attempt_utc)"
            " VALUES (:id, :key, :kind, :machine_id, :severity, :simulated, :subject_id, :now,"
            " 'queued', :now)",
            {
                "id": str(uuid.uuid4()),
                "key": dedupe_key,
                "kind": kind,
                "machine_id": machine_id,
                "severity": severity,
                "simulated": simulated,
                "subject_id": subject_id,
                "now": now.isoformat(),
            },
        )

    def enqueue_leak(self, conn: sqlite3.Connection, alert: dict, now: datetime) -> None:
        if not self.enabled:
            return
        waiting = conn.execute(
            "SELECT id FROM notifications WHERE kind = 'leak' AND subject_id = ?"
            " AND severity = ? AND status = 'queued'",
            (alert["id"], alert["severity"]),
        ).fetchone()
        if waiting:
            return  # that message goes out with the alert's state at sending time
        n = conn.execute(
            "SELECT COUNT(*) FROM notifications"
            " WHERE kind = 'leak' AND subject_id = ? AND severity = ?",
            (alert["id"], alert["severity"]),
        ).fetchone()[0]
        self.enqueue(
            conn,
            f"leak:{alert['id']}:{alert['severity']}:{n}",
            kind="leak",
            machine_id=alert["machine_id"],
            severity=alert["severity"],
            simulated=alert["simulated"],
            subject_id=alert["id"],
            now=now,
        )

    def enqueue_test(self, conn: sqlite3.Connection, now: datetime) -> None:
        self.enqueue(conn, f"test:{uuid.uuid4()}", kind="test", severity="info", now=now)

    # -- what the dashboard shows -------------------------------------------------

    def status(self) -> dict:
        body = {
            "enabled": self.enabled,
            "channel": "telegram",
            "queued": 0,
            "held": 0,
            "failed": 0,
            "failing": False,
            "last_sent_utc": None,
            "last_error": None,
        }
        if not self.enabled:
            return body
        now = self.clock()
        with self.store.transaction() as conn:
            queued, waiting = conn.execute(
                "SELECT COUNT(*), MIN(CASE WHEN severity = 'emergency' THEN created_utc END)"
                " FROM notifications WHERE status = 'queued'"
            ).fetchone()
            # For a failed message, next_attempt_utc is when it was given up.
            day_ago = (now - DAY).isoformat()
            failed = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE status = 'failed'"
                " AND next_attempt_utc > ?",
                (day_ago,),
            ).fetchone()[0]
            error = conn.execute(
                "SELECT last_error FROM notifications WHERE last_error IS NOT NULL AND"
                " (status = 'queued' OR (status = 'failed' AND next_attempt_utc > ?))"
                " ORDER BY next_attempt_utc DESC LIMIT 1",
                (day_ago,),
            ).fetchone()
            last_sent = conn.execute("SELECT MAX(sent_utc) FROM notifications").fetchone()[0]
            held, _ = self._held(conn)
        late = waiting is not None and now - datetime.fromisoformat(waiting) > FAILING_AFTER
        last_error = error[0] if error else None
        return body | {
            "queued": queued,
            "held": held,
            "failed": failed,
            "failing": bool(failed or late or self._worker_failed),
            "last_sent_utc": last_sent,
            "last_error": "internal_error" if self._worker_failed else last_error,
        }

    # -- sending --------------------------------------------------------------------

    def start(self) -> None:
        if self.enabled and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="phone-alerts", daemon=True)
            self._thread.start()

    def stop(self, timeout_s: float = 12.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
                self._worker_failed = False
            except Exception as exc:
                # Only the type: the text could contain anything.
                log.error("The phone alert worker failed: %s", type(exc).__name__)
                self._worker_failed = True

    def tick(self) -> None:
        """Add the reminders that are due, then send what is waiting."""
        with self.store.transaction() as conn:
            now = self.clock()
            self._add_reminders(conn, now)
            self._add_camera_problems(conn, now)
            self._add_summary(conn, now)
        while not self._stop.is_set():
            now = self.clock()
            if self._paused_until and now < self._paused_until:
                return
            with self.store.transaction() as conn:
                row = self._next(conn, now)
            if row is None or not self._deliver(row):
                return  # after a failure, one attempt per tick is enough

    def _add_reminders(self, conn: sqlite3.Connection, now: datetime) -> None:
        alerts = conn.execute(
            "SELECT id, machine_id, severity, simulated FROM leak_alerts"
            " WHERE status = 'open' AND severity = 'emergency'"
        ).fetchall()
        for alert in alerts:
            earlier = conn.execute(
                "SELECT MIN(created_utc) AS first, MAX(sent_utc) AS last,"
                " SUM(status = 'queued') AS queued FROM notifications"
                " WHERE kind = 'leak' AND subject_id = ? AND severity = 'emergency'",
                (alert["id"],),
            ).fetchone()
            if earlier["queued"]:
                continue  # never pile up reminders behind a message that is still waiting
            if earlier["last"]:
                first_hour = now - datetime.fromisoformat(earlier["first"]) < HOUR
                slow = max(self._repeat_min, SLOW_REPEAT_MIN)
                wait = timedelta(minutes=self._repeat_min if first_hour else slow)
                if now - datetime.fromisoformat(earlier["last"]) < wait:
                    continue
            # Without any message yet, phone alerts were off when this alert was opened.
            self.enqueue_leak(conn, dict(alert), now)

    def _add_camera_problems(self, conn: sqlite3.Connection, now: datetime) -> None:
        if now - self._started < CAMERA_WAIT:
            return  # after a restart, give the watchers time to report again
        for camera in camera_states(self.store, now):
            state, since = camera["state"], camera["state_since_utc"]
            if state not in CAMERA_PROBLEMS or now - datetime.fromisoformat(since) < CAMERA_WAIT:
                continue
            self.enqueue(
                conn,
                f"camera:{camera['machine_id']}:{state}:{since}",
                kind="camera",
                machine_id=camera["machine_id"],
                severity="warning",
                simulated=camera["simulated"],
                subject_id=state,
                now=now,
            )

    @staticmethod
    def _held(conn: sqlite3.Connection) -> tuple[int, str | None]:
        """How many messages were held since the last summary, and when the first one was."""
        # For a held message, next_attempt_utc is when it was held.
        row = conn.execute(
            "SELECT COUNT(*), MIN(next_attempt_utc) FROM notifications WHERE status = 'held'"
            " AND next_attempt_utc >= COALESCE("
            "(SELECT MAX(created_utc) FROM notifications WHERE kind = 'summary'), '')"
        ).fetchone()
        return row[0], row[1]

    def _add_summary(self, conn: sqlite3.Connection, now: datetime) -> None:
        count, first = self._held(conn)
        if count and now - datetime.fromisoformat(first) >= HOUR:
            self.enqueue(
                conn,
                f"summary:{now.isoformat()}",
                kind="summary",
                severity="info",
                subject_id=str(count),  # the number to report
                now=now,
            )

    def _next(self, conn: sqlite3.Connection, now: datetime) -> dict | None:
        """The next message to send, emergencies first. Settles the ones not to send."""
        rows = conn.execute(
            "SELECT * FROM notifications WHERE status = 'queued' AND next_attempt_utc <= ?"
            " ORDER BY severity = 'emergency' DESC, created_utc, dedupe_key",
            (now.isoformat(),),
        ).fetchall()
        chosen = None
        for row in rows:
            emergency = row["severity"] == "emergency"
            capped = not emergency and row["kind"] not in ("test", "summary")
            if self._handled(conn, row, now):
                outcome = "cancelled"
            elif not emergency and now - datetime.fromisoformat(row["created_utc"]) >= DAY:
                outcome = "failed"
            elif capped and self._sent_last_hour(conn, now) >= MAX_PER_HOUR:
                outcome = "held"
            else:
                chosen = chosen or self._current(conn, dict(row))
                continue
            conn.execute(
                "UPDATE notifications SET status = ?, next_attempt_utc = ? WHERE id = ?",
                (outcome, now.isoformat(), row["id"]),
            )
        return chosen

    @staticmethod
    def _current(conn: sqlite3.Connection, row: dict) -> dict:
        """A leak message describes the alert as it is now, not as it was when queued."""
        if row["kind"] != "leak":
            return row
        alert = conn.execute(
            "SELECT simulated FROM leak_alerts WHERE id = ?", (row["subject_id"],)
        ).fetchone()
        simulated = bool(alert["simulated"]) if alert else bool(row["simulated"])
        # The first message about a real leak must not read like a reminder.
        said = conn.execute(
            "SELECT 1 FROM notifications WHERE kind = 'leak' AND subject_id = ?"
            " AND status = 'sent' AND simulated <= ?",
            (row["subject_id"], simulated),
        ).fetchone()
        return row | {"simulated": simulated, "first": said is None}

    @staticmethod
    def _sent_last_hour(conn: sqlite3.Connection, now: datetime) -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE sent_utc > ? AND severity != 'emergency'"
            " AND kind NOT IN ('test', 'summary')",
            ((now - HOUR).isoformat(),),
        ).fetchone()[0]

    @staticmethod
    def _handled(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> bool:
        """Whether somebody already dealt with what this message is about."""
        if row["kind"] == "leak":
            query = "SELECT 1 FROM leak_alerts WHERE id = ? AND status = 'open'"
            params = (row["subject_id"],)
        elif row["kind"] == "recommendation":
            query = (
                "SELECT 1 FROM approvals WHERE recommendation_id = ? AND urgency = 'immediate'"
                " AND status = 'pending' AND expires_utc > ?"
            )
            params = (row["subject_id"], now.isoformat(timespec="seconds"))
        else:
            return False
        return conn.execute(query, params).fetchone() is None

    def _deliver(self, row: dict) -> bool:
        """Send one message without holding the database, then record the outcome."""
        failure = None
        try:
            self._send(message_text(row, self.clock()))
        except SendError as exc:
            failure = exc
        except Exception as exc:
            log.error("Sending a phone alert failed unexpectedly: %s", type(exc).__name__)
            failure = SendError("internal_error")

        now = self.clock()
        attempts = row["attempts"] + 1
        status, next_attempt = "sent", now
        if failure:
            log.warning("Phone alert not sent (attempt %d): %s", attempts, failure.category)
            if failure.config and row["severity"] != "emergency":
                status = "failed"  # only emergencies wait for somebody to correct the settings
            else:
                status = "queued"
                delay = min(FIRST_RETRY_S * 2 ** min(attempts - 1, 10), MAX_RETRY_S)
                next_attempt += timedelta(seconds=failure.retry_after_s or delay)
            if failure.retry_after_s:
                self._paused_until = next_attempt  # this limit is for every message
        with self.store.transaction() as conn:
            conn.execute(
                "UPDATE notifications SET status = ?, attempts = ?, next_attempt_utc = ?,"
                " sent_utc = ?, last_error = ? WHERE id = ?",
                (
                    status,
                    attempts,
                    next_attempt.isoformat(),
                    None if failure else now.isoformat(),
                    failure.category if failure else None,
                    row["id"],
                ),
            )
        return failure is None


def message_text(row: dict, now: datetime) -> str:
    """Machine ID, severity and time only: it leaves the site through somebody else's servers."""
    created = datetime.fromisoformat(row["created_utc"])
    when = created.strftime("%H:%M UTC" if created.date() == now.date() else "%Y-%m-%d %H:%M UTC")
    machine, kind = row["machine_id"], row["kind"]
    if kind == "test":
        return f"SpindleSage test message, {when}. Nothing to do."
    if kind == "summary":
        return (
            f"SpindleSage held back {row['subject_id']} less urgent messages, {when}. "
            "Check the dashboard."
        )
    if kind == "leak":
        first = row.get("first", row["dedupe_key"].endswith(":0"))
        what = "Possible leak" if first else "Still open: possible leak"
        text = f"{what}, {row['severity'].upper()}, {machine}, {when}."
    elif kind == "camera":
        text = f"{CAMERA_PROBLEMS[row['subject_id']]}, WARNING, {machine}, {when}."
        text += " Leaks are not being watched."
    else:
        text = f"Urgent approval waiting, {machine}, {when}."
    return f"{'SIMULATED. ' if row['simulated'] else ''}{text} Experimental, go and check."
