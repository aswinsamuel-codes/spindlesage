"""Leak alerts and cameras on the server: bound keys, pictures, restarts and retirement."""

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.auth import ApiKeyRegistry
from apps.api.keys import main as keys_main
from apps.api.services import build_services
from apps.api.settings import Settings
from core.event_engine.leaks import LeakAlertService
from core.event_engine.roles import Principal, Role
from core.event_engine.store import OperationsStore

MACHINE, OTHER = "cnc-sim-01", "cnc-sim-02"
CAMERA = Principal("camera", Role.INGEST)
SECOND = Principal("second", Role.INGEST)
LEAD = Principal("carol", Role.MAINTENANCE_LEAD)


def jpeg(text):
    return b"\xff\xd8\xff " + text.encode()


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def forward(self, **kwargs):
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store():
    return OperationsStore()


@pytest.fixture
def leaks(store, clock):
    return LeakAlertService(store, clock)


def report(leaks, principal=CAMERA, severity="warning", picture="1", area=1.0, simulated=False):
    return leaks.report(
        MACHINE, principal, severity=severity, area_percent=area, seconds_visible=5,
        simulated=simulated, snapshot=jpeg(picture),
    )  # fmt: skip


# -- pictures -------------------------------------------------------------------------


def test_the_opening_picture_is_kept_beside_the_newest(leaks, store):
    alert_id = report(leaks)["id"]
    assert store.leak_snapshot(alert_id) == store.leak_snapshot(alert_id, first=True) == jpeg("1")
    report(leaks, picture="2")
    report(leaks, picture="3")
    assert store.leak_snapshot(alert_id, first=True) == jpeg("1")
    assert store.leak_snapshot(alert_id) == jpeg("3")


def test_another_key_can_raise_an_alert_but_not_change_its_pictures(leaks, store):
    alert_id = report(leaks)["id"]
    report(leaks, picture="2", area=2.0)
    raised = report(leaks, SECOND, "emergency", picture="other", area=0.1)
    assert raised["id"] == alert_id and raised["severity"] == "emergency"
    assert raised["area_percent"] == 2.0
    assert store.leak_snapshot(alert_id, first=True) == jpeg("1")
    assert store.leak_snapshot(alert_id) == jpeg("2")
    details = store.audit_events()[-1]["details"]
    assert details["snapshot_stored"] is False and details["area_percent"] == 0.1


def test_pictures_expire_only_after_acknowledgement(leaks, store, clock):
    old = report(leaks)["id"]
    report(leaks, picture="2")
    leaks.acknowledge(old, LEAD, None)
    clock.forward(days=10)
    recent = report(leaks)["id"]
    leaks.acknowledge(recent, LEAD, None)
    clock.forward(days=19, hours=23)
    still_open = report(leaks)["id"]
    assert leaks.expire_snapshots(30) == 0
    clock.forward(hours=1)
    assert leaks.expire_snapshots(0) == 0 and store.leak_snapshot(old)
    assert leaks.expire_snapshots(30) == 1
    assert store.leak_snapshot(old) is None and store.leak_snapshot(old, first=True) is None
    assert store.leak_snapshot(recent) and store.leak_snapshot(still_open)
    # The row and the hashes of its pictures stay.
    assert store.get_leak_alert(old)["acknowledged_by"] == "carol"
    events = store.audit_events(old)
    assert events[-1]["action"] == "leak.snapshots_expired" and events[-1]["actor"] == "system"
    assert len([e for e in events if "snapshot_sha256" in e["details"]]) == 2
    clock.forward(days=3650)
    assert leaks.expire_snapshots(30) == 1  # the recent one; the open one is never deleted
    assert store.leak_snapshot(still_open) == jpeg("1")
    assert leaks.expire_snapshots(30) == 0
    assert store.verify_audit_chain().ok


def test_a_deleted_picture_is_gone_from_the_file(tmp_path, clock):
    path = tmp_path / "ops.db"
    store = OperationsStore(path)
    leaks = LeakAlertService(store, clock)
    leaks.acknowledge(report(leaks, picture="FINDME" * 2000)["id"], LEAD, None)
    assert b"FINDMEFINDME" in path.read_bytes()
    clock.forward(days=30)
    leaks.expire_snapshots(30)
    store.close()
    assert b"FINDMEFINDME" not in path.read_bytes()


# -- cameras --------------------------------------------------------------------------


def test_a_silent_camera_is_offline_after_a_restart(tmp_path, clock):
    path = tmp_path / "ops.db"
    store = OperationsStore(path)
    learned = clock.now - timedelta(minutes=5)
    LeakAlertService(store, clock).camera_seen(MACHINE, "clear", False, learned)
    seen = clock.now.isoformat()
    store.close()
    clock.forward(seconds=31)
    (camera,) = LeakAlertService(OperationsStore(path), clock).cameras()
    assert camera == {
        "machine_id": MACHINE,
        "state": "offline",
        "simulated": False,
        "last_seen_utc": seen,
        "state_since_utc": seen,
        "learned_utc": learned.isoformat(),
    }


def test_state_since_changes_only_with_the_state(leaks, clock):
    start = clock.now.isoformat()
    for _ in range(3):
        leaks.camera_seen(MACHINE, "clear", False)
        clock.forward(seconds=10)
    assert leaks.cameras()[0]["state_since_utc"] == start
    leaks.camera_seen(MACHINE, "view_blocked", False)
    changed = clock.now.isoformat()
    assert leaks.cameras()[0]["state_since_utc"] == changed
    clock.forward(seconds=40)  # nobody knows what the camera saw in between
    leaks.camera_seen(MACHINE, "view_blocked", False)
    assert leaks.cameras()[0]["state_since_utc"] == clock.now.isoformat()


# -- through the API ------------------------------------------------------------------

KEYS = {
    "k-any": ("gateway", Role.INGEST),
    "k-view": ("vera", Role.VIEWER),
    "k-tech": ("alice", Role.TECHNICIAN),
    "k-lead": ("carol", Role.MAINTENANCE_LEAD),
    "k-admin": ("root", Role.ADMIN),
}
REPORT = {
    "severity": "warning",
    "area_percent": 1,
    "seconds_visible": 5,
    "snapshot": base64.b64encode(jpeg("1")).decode(),
}


@pytest.fixture(scope="module")
def built():
    return build_services(Settings(db_path=":memory:", ai4i_path=None))


@pytest.fixture
def api(built):
    built.store.close()
    built.store = built.approvals.store = OperationsStore()
    registry, bound = ApiKeyRegistry.from_plain_keys(KEYS).with_key(
        "camera-1", Role.INGEST, [MACHINE]
    )
    client = TestClient(create_app(Settings(db_path=":memory:", ai4i_path=None), built, registry))

    def call(method, path, key, body=None):
        headers = {"X-API-Key": bound if key == "bound" else key}
        return client.request(method, path, json=body, headers=headers)

    call.store = built.store
    return call


def test_a_bound_key_reports_only_for_its_machine(api):
    for path, body, status in (("camera", {"state": "clear"}, 200), ("leak-alerts", REPORT, 201)):
        assert api("POST", f"/machines/{MACHINE}/{path}", "bound", body).status_code == status
        assert api("POST", f"/machines/{OTHER}/{path}", "bound", body).status_code == 403
        assert api("POST", f"/machines/{OTHER}/{path}", "k-any", body).status_code == status

    reading = {
        "timestamp": "2026-11-20T09:00:00+00:00", "product_type": "M", "air_temperature_k": 300,
        "process_temperature_k": 310, "rotational_speed_rpm": 1500, "torque_nm": 40,
        "tool_wear_min": 10,
    }  # fmt: skip
    batch = {"readings": [{**reading, "machine_id": m} for m in (MACHINE, OTHER)]}
    body = api("POST", "/telemetry", "bound", batch).json()
    assert body["accepted"] == 1
    (refused,) = body["rejected"]
    assert refused["machine_id"] == OTHER
    assert refused["issues"][0]["rule"] == "machine_not_allowed"


@pytest.mark.parametrize(
    "key, status", [("k-view", 403), ("k-any", 403), ("k-tech", 200), ("k-lead", 200),
                    ("k-admin", 403)],
)  # fmt: skip
def test_who_may_open_leak_pictures(api, key, status):
    alert_id = api("POST", f"/machines/{MACHINE}/leak-alerts", "bound", REPORT).json()["id"]
    newer = {**REPORT, "snapshot": base64.b64encode(jpeg("2")).decode()}
    api("POST", f"/machines/{MACHINE}/leak-alerts", "bound", newer)
    url = f"/leak-alerts/{alert_id}/snapshot"
    for query, picture in (("", "2"), ("?which=latest", "2"), ("?which=first", "1")):
        reply = api("GET", url + query, key)
        assert reply.status_code == status
        if status == 200:
            assert base64.b64decode(reply.json()["jpeg"]) == jpeg(picture)


def test_the_heartbeat_carries_when_the_floor_was_learned(api):
    url = f"/machines/{MACHINE}/camera"
    beat = {"state": "clear", "learned_utc": "2026-12-01T10:00:00+01:00"}
    assert api("POST", url, "bound", beat).status_code == 200
    body = api("GET", "/leak-alerts", "k-view").json()
    assert body["cameras"][0]["learned_utc"] == "2026-12-01T09:00:00+00:00"
    assert "Not a safety device" in body["notice"]
    api("POST", url, "bound", {"state": "learning"})
    assert api("GET", "/leak-alerts", "k-view").json()["cameras"][0]["learned_utc"] is None
    for bad in ("2026-12-01T10:00:00", "0001-01-01T00:00:00+14:00"):
        beat = {"state": "clear", "learned_utc": bad}
        assert api("POST", url, "bound", beat).status_code == 422


def test_a_camera_can_be_retired_and_comes_back(api):
    url = f"/machines/{MACHINE}/camera"
    assert api("POST", f"{url}/retire", "k-lead").status_code == 404
    api("POST", url, "bound", {"state": "clear"})
    for key in ("k-view", "k-tech", "k-admin", "bound"):
        assert api("POST", f"{url}/retire", key).status_code == 403
    assert api("POST", f"{url}/retire", "k-lead").status_code == 200
    assert api("GET", "/leak-alerts", "k-view").json()["cameras"] == []
    assert api("POST", f"{url}/retire", "k-lead").status_code == 404
    (event,) = api.store.audit_events(MACHINE)
    assert event["action"] == "camera.retired" and event["actor"] == "carol"
    api("POST", url, "bound", {"state": "clear"})
    assert api("GET", "/leak-alerts", "k-view").json()["cameras"][0]["state"] == "clear"


def test_old_pictures_are_deleted_when_the_api_starts(tmp_path, built):
    path = tmp_path / "ops.db"
    long_ago = Clock()
    long_ago.now = datetime.now(UTC) - timedelta(days=31)
    store = OperationsStore(path)
    leaks = LeakAlertService(store, long_ago)
    alert_id = report(leaks)["id"]
    leaks.acknowledge(alert_id, LEAD, None)
    built.store = built.approvals.store = store
    app = create_app(Settings(db_path=path, ai4i_path=None), built, ApiKeyRegistry())
    with TestClient(app):
        assert store.leak_snapshot(alert_id) is None
    with pytest.raises(Exception, match="closed"):  # the API closes the store when it stops
        store.audit_events()


# -- key file -------------------------------------------------------------------------


def test_bound_keys_survive_the_key_file(tmp_path, capsys):
    path = tmp_path / "keys.json"
    cli = ["--file", str(path)]
    keys_main([*cli, "add", "--user", "cam", "--role", "ingest", "--machine", MACHINE,
               "--machine", OTHER])  # fmt: skip
    key = next(w for w in capsys.readouterr().out.split() if w.startswith("ss_"))
    keys_main([*cli, "add", "--user", "old", "--role", "ingest"])
    registry = ApiKeyRegistry.from_file(path)
    principal = registry.authenticate(key)
    assert principal.machines == {MACHINE, OTHER}
    assert principal.may_report_for(MACHINE) and not principal.may_report_for("cnc-sim-03")
    assert registry.unbound_ingest_users() == ["old"]
    assert "machines" not in json.loads(path.read_text("utf-8"))["keys"][1]
    capsys.readouterr()
    keys_main([*cli, "list"])
    assert f"only {MACHINE}, {OTHER}" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        keys_main([*cli, "add", "--user", "x", "--role", "viewer", "--machine", MACHINE])


@pytest.mark.parametrize(
    "role, machines", [("ingest", MACHINE), ("ingest", [1]), ("viewer", [MACHINE])]
)
def test_a_wrong_machine_list_is_refused(tmp_path, role, machines):
    path = tmp_path / "keys.json"
    entry = {"key_sha256": "0" * 64, "user_id": "cam", "role": role, "machines": machines}
    path.write_text(json.dumps({"keys": [entry]}), encoding="utf-8")
    with pytest.raises(ValueError, match="cam"):
        ApiKeyRegistry.from_file(path)


def test_the_api_names_users_with_unbound_keys(built, caplog):
    settings = Settings(db_path=":memory:", ai4i_path=None)
    create_app(settings, built, ApiKeyRegistry.from_plain_keys(KEYS))
    assert "gateway" in caplog.text and "k-any" not in caplog.text
