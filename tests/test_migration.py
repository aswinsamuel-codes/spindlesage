"""Databases made by earlier versions open with their data and audit chain intact."""

import sqlite3
from datetime import UTC, datetime

import pytest

from core.event_engine.leaks import LeakAlertService
from core.event_engine.roles import Principal, Role
from core.event_engine.store import OperationsStore

# Copied from core/event_engine/store.py at 6c6551c (v0.1.0). Do not update.
V01 = """
CREATE TABLE IF NOT EXISTS recommendations (
    id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    engine TEXT NOT NULL,
    mode TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    approval_status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rec_machine ON recommendations (machine_id, created_utc);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    recommendation_id TEXT NOT NULL REFERENCES recommendations (id),
    machine_id TEXT NOT NULL,
    action_index INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    urgency TEXT NOT NULL,
    description TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    expires_utc TEXT NOT NULL,
    decided_by TEXT,
    decided_utc TEXT,
    decision_note TEXT,
    completed_by TEXT,
    completed_utc TEXT,
    completion_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_approval_status ON approvals (status, created_utc);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    ts_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    action TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    details TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""

# Added at 708761c, the baseline before v0.2.
V01_LEAKS = """
CREATE TABLE IF NOT EXISTS leak_alerts (
    id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    severity TEXT NOT NULL,
    area_percent REAL NOT NULL,
    seconds_visible REAL NOT NULL,
    simulated INTEGER NOT NULL,
    status TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_utc TEXT,
    note TEXT,
    snapshot BLOB
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_leak ON leak_alerts (machine_id)
    WHERE status = 'open';
"""

# Written by v0.1 code: the hash is a constant, so a change to the hashing would show here.
AUDIT_ROW = (
    "11111111-1111-4111-8111-111111111111",
    "2026-11-20T09:00:00+00:00",
    "alice",
    "technician",
    "recommendation.created",
    "recommendation",
    "rec-1",
    '{"machine_id":"cnc-sim-01","mode":"full"}',
    "0" * 64,
    "4ab181babd3c5ae059488fa3cb9867b5c946d11920a4f9b7431fbb09af0ad6da",
)
OLD_PICTURE = b"\xff\xd8\xff old"
NOW = "2026-11-20T09:00:00+00:00"


# Copied from core/event_engine/store.py at 1b9bfc7 (v0.2 before company sign-in). Do not update.
V02 = """
CREATE TABLE IF NOT EXISTS recommendations (
    id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    engine TEXT NOT NULL,
    mode TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    approval_status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rec_machine ON recommendations (machine_id, created_utc);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    recommendation_id TEXT NOT NULL REFERENCES recommendations (id),
    machine_id TEXT NOT NULL,
    action_index INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    urgency TEXT NOT NULL,
    description TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    expires_utc TEXT NOT NULL,
    decided_by TEXT,
    decided_utc TEXT,
    decision_note TEXT,
    completed_by TEXT,
    completed_utc TEXT,
    completion_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_approval_status ON approvals (status, created_utc);

CREATE TABLE IF NOT EXISTS leak_alerts (
    id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    severity TEXT NOT NULL,
    area_percent REAL NOT NULL,
    seconds_visible REAL NOT NULL,
    simulated INTEGER NOT NULL,
    status TEXT NOT NULL,
    acknowledged_by TEXT,
    acknowledged_utc TEXT,
    note TEXT,
    snapshot BLOB
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_open_leak ON leak_alerts (machine_id)
    WHERE status = 'open';

CREATE TABLE IF NOT EXISTS camera_status (
    machine_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    simulated INTEGER NOT NULL,
    seen_utc TEXT NOT NULL,
    state_since_utc TEXT NOT NULL,
    learned_utc TEXT,
    retired_utc TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    machine_id TEXT,
    severity TEXT NOT NULL,
    simulated INTEGER NOT NULL,
    subject_id TEXT,
    created_utc TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_utc TEXT NOT NULL,
    sent_utc TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_notify_due ON notifications (status, next_attempt_utc);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    ts_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    action TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    details TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""


def old_database(path, ddl):
    conn = sqlite3.connect(path)
    conn.executescript(ddl)
    conn.execute(
        "INSERT INTO recommendations VALUES ('rec-1', 'cnc-sim-01', ?, 'alice', 'rules', 'full',"
        " 'high', 'pending_approval', '{}')",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO approvals (id, recommendation_id, machine_id, action_index, action_type,"
        " urgency, description, evidence_ids, status, requested_by, created_utc, expires_utc)"
        " VALUES ('app-1', 'rec-1', 'cnc-sim-01', 0, 'inspect', 'next_stop', 'Look', '[]',"
        " 'pending', 'alice', ?, ?)",
        (NOW, NOW),
    )
    conn.execute(
        "INSERT INTO audit_events (event_id, ts_utc, actor, actor_role, action, subject_type,"
        " subject_id, details, prev_hash, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        AUDIT_ROW,
    )
    if "leak_alerts" in ddl:
        conn.execute(
            "INSERT INTO leak_alerts VALUES ('leak-1', 'cnc-sim-01', ?, ?, 'warning', 1.0, 5.0, 0,"
            " 'open', NULL, NULL, NULL, ?)",
            (NOW, NOW, OLD_PICTURE),
        )
    conn.commit()
    conn.close()


def shape(store):
    rows = store._conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    return [tuple(row) for row in rows]


@pytest.mark.parametrize("ddl", [V01, V01 + V01_LEAKS], ids=["v0.1.0", "baseline"])
def test_an_old_database_opens_intact(tmp_path, ddl):
    path = tmp_path / "old.db"
    old_database(path, ddl)
    store = OperationsStore(path)
    assert store.verify_audit_chain().to_dict() == {
        "ok": True, "records": 1, "first_broken_seq": None, "reason": None,
    }  # fmt: skip
    assert store.get_recommendation("rec-1")["risk_level"] == "high"
    assert store.get_approval("app-1")["status"] == "pending"
    before = shape(store)
    store.close()
    again = OperationsStore(path)  # a second start changes nothing
    assert shape(again) == before == shape(OperationsStore())
    assert again.verify_audit_chain().records == 1


def test_an_old_open_alert_gets_the_first_reporter(tmp_path):
    path = tmp_path / "old.db"
    old_database(path, V01 + V01_LEAKS)
    store = OperationsStore(path)
    leaks = LeakAlertService(store, lambda: datetime(2026, 12, 1, tzinfo=UTC))
    assert store.leak_snapshot("leak-1") == store.leak_snapshot("leak-1", True) == OLD_PICTURE

    def report(user, picture):
        return leaks.report(
            "cnc-sim-01", Principal(user, Role.INGEST), severity="warning", area_percent=2,
            seconds_visible=9, simulated=False, snapshot=picture,
        )  # fmt: skip

    assert report("first", b"new")["id"] == "leak-1"
    report("second", b"other")
    assert store.leak_reporter("leak-1") == "first"
    assert store.leak_snapshot("leak-1") == b"new"
    assert store.leak_snapshot("leak-1", True) == OLD_PICTURE
    assert store.verify_audit_chain().ok


def test_a_failed_upgrade_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    old_database(path, V01 + V01_LEAKS)
    columns = {"reported_by": "TEXT", "bad": "TEXT; nonsense"}
    monkeypatch.setattr("core.event_engine.store._LEAK_ALERT_COLUMNS", columns)
    with pytest.raises(sqlite3.Error):
        OperationsStore(path)
    conn = sqlite3.connect(path)
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    present = {row[1] for row in conn.execute("PRAGMA table_info(leak_alerts)")}
    conn.close()
    assert "notifications" not in names and "reported_by" not in present


def test_v01_statements_still_work_on_an_upgraded_database(tmp_path):
    path = tmp_path / "new.db"
    OperationsStore(path).close()
    conn = sqlite3.connect(path)
    conn.executescript(V01 + V01_LEAKS)
    # v0.1 names its columns, so the new ones do not disturb it.
    conn.execute(
        "INSERT INTO leak_alerts (id, machine_id, created_utc, updated_utc, severity,"
        " area_percent, seconds_visible, simulated, status, snapshot)"
        " VALUES ('x', 'm', 't', 't', 'warning', 1, 1, 0, 'open', ?)",
        (OLD_PICTURE,),
    )
    conn.commit()
    conn.close()
    assert OperationsStore(path).leak_snapshot("x") == OLD_PICTURE


def _tables(conn) -> dict[str, str]:
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
    return {row[0]: row[1] for row in rows}


def v02_database(path):
    """A database exactly as v0.2's own migration left it: V02 plus its two added columns."""
    old_database(path, V02)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE leak_alerts ADD COLUMN reported_by TEXT")
    conn.execute("ALTER TABLE leak_alerts ADD COLUMN latest_snapshot BLOB")
    conn.commit()
    conn.close()


def test_a_v02_database_gains_only_the_sessions_table(tmp_path):
    path = tmp_path / "v02.db"
    v02_database(path)
    conn = sqlite3.connect(path)
    before = _tables(conn)
    conn.close()

    store = OperationsStore(path)
    after = _tables(store._conn)
    # Every v0.2 table and index is exactly as it was; only the new ones were added.
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) == {"oidc_sessions", "idx_oidc_sessions_expiry"}
    columns = [r["name"] for r in store._conn.execute("PRAGMA table_info(oidc_sessions)")]
    assert columns == ["token_sha256", "user_id", "role", "subject", "display_name",
                       "created_at", "expires_at"]  # fmt: skip
    assert store._conn.execute("SELECT COUNT(*) FROM oidc_sessions").fetchone()[0] == 0
    assert store.get_recommendation("rec-1")["risk_level"] == "high"
    assert store.get_approval("app-1")["status"] == "pending"
    assert store.verify_audit_chain().ok
    store.close()
    assert shape(OperationsStore(path)) == shape(OperationsStore())  # again: no change


def test_a_failed_sessions_migration_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "v02.db"
    v02_database(path)
    import core.event_engine.store as store_module

    broken = store_module._SCHEMA + "\nCREATE TABLE broken (;\n"
    monkeypatch.setattr(store_module, "_SCHEMA", broken)
    with pytest.raises(sqlite3.Error):
        OperationsStore(path)
    conn = sqlite3.connect(path)
    names = set(_tables(conn))
    conn.close()
    assert "oidc_sessions" not in names  # one transaction: all or nothing
