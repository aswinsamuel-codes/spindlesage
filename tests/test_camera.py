"""Leak detection on simulated scenes, the camera watcher, and the alert API."""

import ast
import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.auth import ApiKeyRegistry
from apps.api.services import build_services
from apps.api.settings import Settings
from core.event_engine.leaks import LeakAlertService
from core.event_engine.roles import Principal, Role
from core.event_engine.store import OperationsStore
from integrations.camera import __main__ as cli
from integrations.camera.sources import simulated_leak, video_file
from integrations.camera.watcher import LeakWatcher, crop, parse_region, snapshot
from integrations.sink import SinkError
from intelligence.vision.leak import LeakDetector, shrink

FPS = 2.0
MACHINE = "cnc-sim-01"
Y, X = np.mgrid[0:360, 0:640]
FLOOR = 150 + 12 * np.sin(X / 90) + 8 * np.cos(Y / 70)


def watch(draw, seconds):
    """Run a drawn scene; return the alerts with their times, and the states seen."""
    rng, detector = np.random.default_rng(1), LeakDetector()
    alerts, states = [], []
    for index in range(int(seconds * FPS)):
        now = index / FPS
        picture = draw(FLOOR.copy(), now) + rng.normal(0, 3, FLOOR.shape)
        seen = detector.update(np.clip(picture, 0, 255), now)
        states.append(seen.state)
        if seen.alert:
            alerts.append((now, seen.alert))
    return alerts, states


def puddle(rate, start=15.0, darker=45):
    def draw(floor, now):
        radius = rate * np.sqrt(max(0.0, now - start))
        floor[np.hypot(X - 320, Y - 180) < radius] -= darker
        return floor

    return draw


# -- detector -------------------------------------------------------------------------


@pytest.mark.parametrize("rate", [6, 14, 30])
def test_a_spreading_puddle_is_an_emergency(rate):
    alerts, _ = watch(puddle(rate), 75)
    assert alerts[0][1].severity == "emergency"
    assert alerts[0][0] < 60


def test_a_lighter_puddle_is_found_too():
    alerts, _ = watch(puddle(14, darker=-40), 60)
    assert alerts[0][1].severity == "emergency"


def test_a_dry_floor_with_changing_light_stays_quiet():
    alerts, _ = watch(lambda floor, now: floor * (1 + 0.25 * np.sin(now / 20)), 180)
    assert alerts == []


def test_people_walking_past_are_ignored():
    def draw(floor, now):
        x = int(now * 90) % 900
        floor[120:340, x : x + 50] = 40
        return floor

    # They also walk through while the floor is being learned.
    assert watch(draw, 120)[0] == []


def test_someone_standing_for_a_while_is_not_an_emergency():
    def draw(floor, now):
        if 15 < now < 55:
            sway = int(4 * np.sin(now))
            floor[120:340, 300 + sway : 350 + sway] = 40
        return floor

    assert watch(draw, 100)[0] == []


def test_a_dropped_object_is_a_warning_after_a_minute():
    def draw(floor, now):
        if now > 15:
            floor[200:260, 300:380] = 40
        return floor

    alerts, _ = watch(draw, 120)
    assert [a.severity for _, a in alerts] == ["warning"]
    assert alerts[0][0] > 75


def test_a_covered_camera_is_reported():
    _, states = watch(lambda floor, now: floor if now < 15 else np.full_like(floor, 2), 20)
    assert states[-1] == "view_blocked"


def test_it_alerts_again_after_a_clean_up():
    def draw(floor, now):
        return puddle(14)(floor, now) if now < 45 else puddle(14, start=70)(floor, now)

    alerts, states = watch(draw, 110)
    assert "clear" in states[int(50 * FPS) : int(70 * FPS)]
    assert any(t < 45 for t, _ in alerts) and any(t > 70 for t, _ in alerts)


def test_the_picture_size_may_not_change():
    detector = LeakDetector()
    for second in range(12):
        detector.update(FLOOR, second)
    with pytest.raises(ValueError, match="size changed"):
        detector.update(FLOOR[:200], 13)
    with pytest.raises(ValueError, match="greyscale"):
        shrink(np.zeros((10, 10, 3)))


# -- watcher --------------------------------------------------------------------------


class FakeApi:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, path, body):
        self.calls.append((path, body))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return answer, {"detail": "no"}

    def alerts(self):
        return [body for path, body in self.calls if path.endswith("/leak-alerts")]


def test_the_simulated_leak_reaches_the_api_with_a_picture():
    api = FakeApi()
    LeakWatcher(MACHINE, api, simulated=True).run(simulated_leak(FPS, realtime=False))
    first = api.alerts()[0]
    assert first["severity"] == "emergency" and first["simulated"] is True
    assert base64.b64decode(first["snapshot"]).startswith(b"\xff\xd8\xff")
    states = [body["state"] for path, body in api.calls if path.endswith("/camera")]
    assert states[0] == "learning" and "clear" in states and states[-1] == "alert"


def test_an_alert_is_kept_until_the_api_is_back():
    class Down(FakeApi):
        def __call__(self, path, body):
            status, payload = super().__call__(path, body)
            if path.endswith("/leak-alerts") and len(self.alerts()) < 3:
                raise SinkError("down", retryable=True)
            return status, payload

    api = Down()
    frames = simulated_leak(FPS, seconds=45, realtime=False)
    LeakWatcher(MACHINE, api, encode=lambda _: "x").run(frames)
    areas = [alert["area_percent"] for alert in api.alerts()]
    assert len(areas) >= 3 and areas == sorted(areas)  # retried with the newest reading


def test_no_video_is_reported_and_a_refused_key_stops_the_watcher():
    api = FakeApi()
    LeakWatcher(MACHINE, api).step(0, None)
    assert api.calls[0][1]["state"] == "no_video"
    with pytest.raises(SinkError, match="HTTP 403"):
        LeakWatcher(MACHINE, FakeApi(403)).step(0, None)
    LeakWatcher(MACHINE, FakeApi(503)).step(0, None)  # retried later, does not stop


def test_regions():
    frame = np.zeros((100, 200, 3), np.uint8)
    assert crop(frame, parse_region("0,0.5,1,0.5")).shape == (50, 200, 3)
    for bad in ("1,2", "a,b,c,d", "0.5,0,0.6,1", "-0.1,0,1,1", "0,0,0,1", "nan,0,1,1"):
        with pytest.raises(ValueError, match="region"):
            parse_region(bad)


def test_large_pictures_are_shrunk():
    cv2 = pytest.importorskip("cv2")
    data = base64.b64decode(snapshot(np.zeros((1080, 1920, 3), np.uint8)))
    assert cv2.imdecode(np.frombuffer(data, np.uint8), 1).shape == (360, 640, 3)


def test_a_video_file_is_read_on_its_own_clock(tmp_path):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "clip.avi")
    out = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    for _ in range(50):
        out.write(np.zeros((48, 64, 3), np.uint8))
    out.release()
    times = [now for now, _ in video_file(path, 2)]
    assert times == pytest.approx([0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5])
    with pytest.raises(SystemExit, match="Cannot open"):
        next(video_file(str(tmp_path / "missing.avi"), 2))


def test_the_camera_address_is_not_a_command_line_option(monkeypatch):
    monkeypatch.setenv("SPINDLESAGE_INGEST_KEY", "k")
    monkeypatch.delenv("SPINDLESAGE_CAMERA_URL", raising=False)
    with pytest.raises(SystemExit, match="SPINDLESAGE_CAMERA_URL"):
        cli.main(["--machine", MACHINE, "--source", "stream"])
    for bad in (["--fps", "0"], ["--min-area", "90"], ["--region", "2"]):
        with pytest.raises(SystemExit):
            cli.main(["--machine", MACHINE, "--source", "simulated", *bad])


def test_the_watcher_only_calls_its_two_endpoints():
    tree = ast.parse(Path("integrations/camera/watcher.py").read_text(encoding="utf-8"))
    paths = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "_try_post"
    }
    assert paths == {"camera", "leak-alerts"}


# -- alerts and API -------------------------------------------------------------------

GATEWAY = Principal("camera", Role.INGEST)
JPEG = b"\xff\xd8\xff picture"
REPORT = {
    "severity": "emergency",
    "area_percent": 3.2,
    "seconds_visible": 12,
    "snapshot": base64.b64encode(JPEG).decode(),
}


def test_a_silent_camera_becomes_offline():
    now = [datetime(2026, 12, 1, tzinfo=UTC)]
    service = LeakAlertService(OperationsStore(), clock=lambda: now[0])
    service.camera_seen(MACHINE, "clear", False)
    assert service.cameras()[0]["state"] == "clear"
    now[0] += timedelta(seconds=31)
    assert service.cameras()[0]["state"] == "offline"


def test_one_open_alert_per_machine_that_only_gets_more_serious():
    store = OperationsStore()
    service = LeakAlertService(store)
    base = {"seconds_visible": 10, "snapshot": JPEG}

    def report(severity, area, simulated):
        return service.report(
            MACHINE, GATEWAY, severity=severity, area_percent=area, simulated=simulated, **base
        )

    first = report("warning", 1, True)
    assert report("emergency", 4, True)["id"] == first["id"]
    latest = report("warning", 2, False)
    assert latest["severity"] == "emergency" and latest["simulated"] is False
    assert len(store.list_leak_alerts()) == 1

    service.acknowledge(first["id"], Principal("alice", Role.TECHNICIAN), "wiped up")
    assert report("emergency", 1, False)["id"] != first["id"]
    assert store.list_leak_alerts()[0]["status"] == "open"
    assert store.leak_snapshot(first["id"]) == JPEG
    assert store.verify_audit_chain().ok


KEYS = {
    "k-cam": ("camera", Role.INGEST),
    "k-tech": ("alice", Role.TECHNICIAN),
    "k-view": ("vera", Role.VIEWER),
}


@pytest.fixture(scope="module")
def api():
    settings = Settings(db_path=":memory:", ai4i_path=None, demo_scenario="healthy")
    app = create_app(settings, build_services(settings), ApiKeyRegistry.from_plain_keys(KEYS))
    client = TestClient(app)

    def call(method, path, key, body=None):
        return client.request(method, path, json=body, headers={"X-API-Key": key})

    return call


def test_report_view_and_acknowledge(api):
    path = f"/machines/{MACHINE}"
    assert api("POST", f"{path}/camera", "k-cam", {"state": "alert"}).status_code == 200
    created = api("POST", f"{path}/leak-alerts", "k-cam", REPORT)
    assert created.status_code == 201
    alert_id = created.json()["id"]

    listing = api("GET", "/leak-alerts", "k-view").json()
    assert listing["alerts"][0]["status"] == "open" and "snapshot" not in listing["alerts"][0]
    assert listing["cameras"][0]["state"] == "alert"
    picture = api("GET", f"/leak-alerts/{alert_id}/snapshot", "k-view").json()["jpeg"]
    assert base64.b64decode(picture) == JPEG

    ack = f"/leak-alerts/{alert_id}/acknowledge"
    assert api("POST", ack, "k-view", {}).status_code == 403
    assert api("POST", ack, "k-cam", {}).status_code == 403
    done = api("POST", ack, "k-tech", {"note": "wiped up"})
    assert done.json()["acknowledged_by"] == "alice"
    assert api("POST", ack, "k-tech", {}).status_code == 409


def test_bad_reports_are_refused(api):
    path = f"/machines/{MACHINE}/leak-alerts"
    assert api("POST", path, "k-tech", REPORT).status_code == 403
    assert api("POST", "/machines/nope/leak-alerts", "k-cam", REPORT).status_code == 404
    for change in ({"snapshot": "!!"}, {"snapshot": "aGk="}, {"area_percent": 101}):
        assert api("POST", path, "k-cam", {**REPORT, **change}).status_code == 422
    assert api("GET", "/leak-alerts", "k-cam").status_code == 403
    assert api("GET", "/leak-alerts/nope/snapshot", "k-view").status_code == 404
    assert api("POST", "/leak-alerts/nope/acknowledge", "k-tech", {}).status_code == 404
