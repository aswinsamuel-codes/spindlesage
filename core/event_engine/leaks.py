"""Leak alerts from cameras. They tell people; nothing here acts on a machine.

A machine has at most one open alert. While it is open, a new report updates it, so a
spreading leak does not fill the screen with copies. Closing an alert needs a named person.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.event_engine.approvals import ApprovalError
from core.event_engine.roles import Principal
from core.event_engine.store import OperationsStore

CAMERA_OFFLINE_S = 30.0


class LeakAlertNotFound(ApprovalError):
    status_code = 404


class LeakAlertClosed(ApprovalError):
    status_code = 409


@dataclass(frozen=True)
class CameraStatus:
    state: str
    simulated: bool
    seen: datetime


class LeakAlertService:
    def __init__(
        self,
        store: OperationsStore,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.store, self.clock = store, clock
        self._cameras: dict[str, CameraStatus] = {}

    def camera_seen(self, machine_id: str, state: str, simulated: bool) -> None:
        self._cameras[machine_id] = CameraStatus(state, simulated, self.clock())

    def cameras(self) -> list[dict]:
        now = self.clock()
        return [
            {
                "machine_id": machine_id,
                # A watcher that stops reporting must not look like a dry floor.
                "state": "offline"
                if (now - camera.seen).total_seconds() > CAMERA_OFFLINE_S
                else camera.state,
                "simulated": camera.simulated,
                "last_seen_utc": camera.seen.isoformat(),
            }
            for machine_id, camera in sorted(self._cameras.items())
        ]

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
                "area_percent": area_percent,
                "seconds_visible": seconds_visible,
                # A real report must never stay labelled as a simulation.
                "simulated": alert["simulated"] and simulated,
            }
            self.store.save_leak_alert(conn, alert, snapshot)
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
