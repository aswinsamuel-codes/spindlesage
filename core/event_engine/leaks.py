"""Leak alerts from cameras. They tell people; nothing here acts on a machine.

A machine has at most one open alert. While it is open, a new report updates it, so a
spreading leak does not fill the screen with copies. Closing an alert needs a named person.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from core.event_engine.approvals import ApprovalError
from core.event_engine.roles import Principal
from core.event_engine.store import OperationsStore

if TYPE_CHECKING:
    from core.event_engine.notifications import Outbox

CAMERA_OFFLINE_S = 30.0


class LeakAlertNotFound(ApprovalError):
    status_code = 404


class LeakAlertClosed(ApprovalError):
    status_code = 409


class CameraNotFound(ApprovalError):
    status_code = 404


def _silent(camera: dict, now: datetime) -> bool:
    seen = datetime.fromisoformat(camera["seen_utc"])
    return (now - seen).total_seconds() > CAMERA_OFFLINE_S


def camera_states(store: OperationsStore, now: datetime) -> list[dict]:
    """Every camera in use. A watcher that stops reporting must not look like a dry floor."""
    out = []
    for camera in store.list_cameras():
        silent = _silent(camera, now)
        out.append(
            {
                "machine_id": camera["machine_id"],
                "state": "offline" if silent else camera["state"],
                "simulated": camera["simulated"],
                "last_seen_utc": camera["seen_utc"],
                "state_since_utc": camera["seen_utc"] if silent else camera["state_since_utc"],
                "learned_utc": camera["learned_utc"],
            }
        )
    return out


class LeakAlertService:
    def __init__(
        self,
        store: OperationsStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        outbox: Outbox | None = None,
    ):
        self.store, self.clock, self.outbox = store, clock, outbox

    def _camera(self, machine_id: str) -> dict | None:
        return next((c for c in self.store.list_cameras() if c["machine_id"] == machine_id), None)

    def camera_seen(
        self, machine_id: str, state: str, simulated: bool, learned: datetime | None = None
    ) -> None:
        now = self.clock()
        with self.store.transaction() as conn:
            known = self._camera(machine_id)
            same = known and known["state"] == state and not _silent(known, now)
            self.store.save_camera(
                conn,
                {
                    "machine_id": machine_id,
                    "state": state,
                    "simulated": simulated,
                    "seen_utc": now.isoformat(),
                    "state_since_utc": known["state_since_utc"] if same else now.isoformat(),
                    "learned_utc": learned.isoformat() if learned else None,
                    "retired_utc": None,  # a retired camera that reports again is back in use
                },
            )

    def cameras(self) -> list[dict]:
        return camera_states(self.store, self.clock())

    def retire_camera(self, machine_id: str, principal: Principal) -> None:
        now = self.clock().isoformat()
        with self.store.transaction() as conn:
            camera = self._camera(machine_id)
            if camera is None:
                raise CameraNotFound(f"No camera is in use for {machine_id}")
            self.store.save_camera(conn, {**camera, "retired_utc": now})
            self.store.append_audit(
                conn,
                ts_utc=now,
                actor=principal.user_id,
                actor_role=principal.role.value,
                action="camera.retired",
                subject_type="camera",
                subject_id=machine_id,
                details={"last_state": camera["state"], "last_seen_utc": camera["seen_utc"]},
            )

    def expire_snapshots(self, days: int) -> int:
        """Delete the pictures of alerts acknowledged at least this many days ago. 0 keeps all."""
        if days <= 0:
            return 0
        now = self.clock()
        with self.store.transaction() as conn:
            until = (now - timedelta(days=days)).isoformat()
            alerts = self.store.delete_leak_snapshots(conn, until)
            for alert in alerts:
                self.store.append_audit(
                    conn,
                    ts_utc=now.isoformat(),
                    actor="system",
                    actor_role="system",
                    action="leak.snapshots_expired",
                    subject_type="leak_alert",
                    subject_id=alert["id"],
                    details={
                        "machine_id": alert["machine_id"],
                        "acknowledged_utc": alert["acknowledged_utc"],
                        "kept_days": days,
                    },
                )
        return len(alerts)

    def report(
        self,
        machine_id: str,
        principal: Principal,
        *,
        severity: str,
        area_percent: float,
        seconds_visible: float,
        simulated: bool,
        snapshot: bytes,
    ) -> dict:
        now = self.clock().isoformat()
        with self.store.transaction() as conn:
            alert = self.store.open_leak_alert(machine_id)
            before = (alert["severity"], alert["simulated"]) if alert else None
            # Only the user who opened an alert may change its picture and measurements.
            reporter = self.store.leak_reporter(alert["id"]) if alert else None
            own = reporter in (None, principal.user_id)
            action = "leak.updated" if alert else "leak.detected"
            if alert is None:
                alert = {
                    "id": str(uuid.uuid4()),
                    "machine_id": machine_id,
                    "created_utc": now,
                    "severity": severity,
                    "status": "open",
                    "acknowledged_by": None,
                    "acknowledged_utc": None,
                    "note": None,
                    "simulated": simulated,
                }
            if severity == "emergency":  # never quietly lowered back to a warning
                alert["severity"] = severity
            alert |= {
                "updated_utc": now,
                # A real report must never stay labelled as a simulation.
                "simulated": alert["simulated"] and simulated,
            }
            if own:
                alert |= {"area_percent": area_percent, "seconds_visible": seconds_visible}
            self.store.save_leak_alert(
                conn, alert, snapshot if own else None, reported_by=principal.user_id
            )
            # Tell phones about a new alert, one that got worse, or a simulation that is now real.
            if self.outbox and before != (alert["severity"], alert["simulated"]):
                self.outbox.enqueue_leak(conn, alert, self.clock())
            self._audit(
                conn,
                now,
                principal,
                action,
                alert,
                severity=severity,
                area_percent=area_percent,
                simulated=simulated,
                snapshot_sha256=hashlib.sha256(snapshot).hexdigest(),
                snapshot_stored=own,
            )
        return alert

    def acknowledge(self, alert_id: str, principal: Principal, note: str | None) -> dict:
        now = self.clock().isoformat()
        with self.store.transaction() as conn:
            alert = self.store.get_leak_alert(alert_id)
            if alert is None:
                raise LeakAlertNotFound(f"Unknown leak alert {alert_id}")
            if alert["status"] != "open":
                raise LeakAlertClosed("This alert was already acknowledged")
            alert |= {
                "status": "acknowledged",
                "acknowledged_by": principal.user_id,
                "acknowledged_utc": now,
                "note": note,
            }
            self.store.save_leak_alert(conn, alert)
            self._audit(conn, now, principal, "leak.acknowledged", alert, note=note)
        return alert

    def _audit(self, conn, now, principal, action, alert, **details) -> None:
        self.store.append_audit(
            conn,
            ts_utc=now,
            actor=principal.user_id,
            actor_role=principal.role.value,
            action=action,
            subject_type="leak_alert",
            subject_id=alert["id"],
            details={"machine_id": alert["machine_id"], **details},
        )
