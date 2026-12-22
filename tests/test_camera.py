"""Leak detection on simulated scenes, the camera watcher, and the alert API."""

import ast
import base64
import os
import socket
import subprocess
import sys
import threading
import time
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
from integrations.camera import check, sources
from integrations.camera.sources import LiveCamera, open_live, simulated_leak, video_file
from integrations.camera.watcher import LeakWatcher, crop, parse_region, snapshot
from integrations.sink import SinkError
from intelligence.vision.leak import LeakDetector, shrink

FPS = 2.0
MACHINE = "cnc-sim-01"
Y, X = np.mgrid[0:360, 0:640]
FLOOR = 150 + 12 * np.sin(X / 90) + 8 * np.cos(Y / 70)


TILES = FLOOR.copy()
TILES[(X % 128 < 2) | (Y % 120 < 2)] -= 25
TILES[:110, 180:460] = 70  # the machine
FROM_CENTRE = np.hypot(X - 320, Y - 180)
both_floors = pytest.mark.parametrize("floor", [FLOOR, TILES], ids=["smooth", "tiled"])


def watch(draw, seconds, base=FLOOR):
    """Run a drawn scene; return the alerts with their times, and the states seen."""
    rng, detector = np.random.default_rng(1), LeakDetector()
    noise = rng.normal(0, 3, (16, *FLOOR.shape))  # drawn once: it is the slow part
    alerts, states = [], []
    for index in range(int(seconds * FPS)):
        now = index / FPS
        picture = draw(base.copy(), now) + noise[rng.integers(16)]
        seen = detector.update(np.clip(picture, 0, 255), now)
        states.append(seen.state)
        if seen.alert:
            alerts.append((now, seen.alert))
    return alerts, states


def puddle(rate, start=15.0, darker=45):
    def draw(floor, now):
        radius = rate * np.sqrt(max(0.0, now - start))
        floor[radius > FROM_CENTRE] -= darker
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


@both_floors
def test_a_dry_floor_with_changing_light_stays_quiet(floor):
    alerts, states = watch(lambda f, now: f * (1 + 0.25 * np.sin(now / 20)), 180, floor)
    assert alerts == []
    assert set(states) == {"learning", "clear"}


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


DRY_S = 20
AFTER = int(DRY_S * FPS)


@both_floors
@pytest.mark.parametrize("grey", [20, 90, 150])
def test_a_cover_is_never_taken_for_a_clear_floor(grey, floor):
    alerts, states = watch(
        lambda f, now: f if now < DRY_S else np.full_like(f, grey), DRY_S + 180, floor
    )
    assert alerts == []
    assert set(states[AFTER + int(FPS) :]) == {"view_blocked"}  # within 1 s
    assert "clear" not in states[AFTER:]


def flood(seconds, spread):
    def draw(floor, now):
        share = min(1.0, max(0.0, (now - DRY_S) / seconds))
        if spread == "even":  # the whole view darkens together
            return floor - 55 * share
        far = np.hypot(320, 180) * (share if spread == "front" else np.sqrt(share))
        floor[far > FROM_CENTRE] -= 55
        return floor

    return draw


@both_floors
@pytest.mark.parametrize("spread", ["front", "puddle", "even"])
@pytest.mark.parametrize("seconds", [2, 5, 15])
def test_a_fast_flood_is_never_clear_again(seconds, spread, floor):
    alerts, states = watch(flood(seconds, spread), 80, floor)
    assert alerts == []
    blocked = states.index("view_blocked")
    assert blocked <= AFTER + seconds * FPS
    assert set(states[blocked:]) == {"view_blocked"}


@both_floors
@pytest.mark.parametrize("spread", ["front", "puddle"])
def test_a_slower_flood_is_an_emergency_that_stays(spread, floor):
    alerts, states = watch(flood(40, spread), 100, floor)
    assert alerts[0][1].severity == "emergency"
    raised = states.index("alert")
    assert set(states[raised:]) == {"alert"}  # also once it fills the view


@both_floors
def test_an_uncovered_camera_is_clear_after_five_matching_seconds(floor):
    alerts, states = watch(
        lambda f, now: np.full_like(f, 90) if DRY_S <= now < DRY_S + 10 else f, 60, floor
    )
    back = int((DRY_S + 10) * FPS)
    assert alerts == []
    assert set(states[AFTER : back + int(5 * FPS)]) == {"view_blocked"}
    assert set(states[back + int(5 * FPS) :]) == {"clear"}


@both_floors
def test_a_leak_under_a_cover_is_not_clear_when_uncovered(floor):
    def draw(f, now):
        if DRY_S <= now < DRY_S + 10:
            return np.full_like(f, 90)
        if now >= DRY_S:
            f[200:300, 300:480] -= 55
        return f

    _, states = watch(draw, 60, floor)
    assert "clear" not in states[AFTER:] and states[-1] == "changed"


@both_floors
@pytest.mark.parametrize("pixels", [150, -150])
def test_a_moved_camera_is_never_clear_and_never_an_emergency(pixels, floor):
    alerts, states = watch(
        lambda f, now: f if now < DRY_S else np.roll(f, pixels, axis=1), 120, floor
    )
    assert "clear" not in states[AFTER:]
    assert "emergency" not in {a.severity for _, a in alerts}


def test_a_flood_during_a_video_gap_is_not_clear():
    detector = LeakDetector()
    for second in range(20):
        detector.update(FLOOR, second)
    assert detector.update(FLOOR - 55, 300).state == "view_blocked"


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


def test_a_new_picture_size_is_learned_again():
    api, now = FakeApi(), [datetime(2026, 12, 1, 14, 2, tzinfo=UTC)]
    watcher = LeakWatcher(MACHINE, api, clock=lambda: now[0])

    def run(seconds, width):
        for second in seconds:
            watcher.step(second, np.full((360, width, 3), 120, np.uint8))

    run(range(12), 640)
    assert "learned_utc" not in api.calls[0][1]  # still learning
    assert api.calls[-1][1] == {
        "state": "clear",
        "simulated": False,
        "learned_utc": "2026-12-01T14:02:00+00:00",
    }
    now[0] += timedelta(hours=1)
    seen = len(api.calls)
    run(range(12, 26), 320)
    bodies = [body for _, body in api.calls[seen:]]
    states = [body["state"] for body in bodies]
    assert states[:2] == ["view_blocked", "learning"] and states[-1] == "clear"
    assert "learned_utc" not in bodies[0] and "learned_utc" not in bodies[1]
    assert bodies[-1]["learned_utc"].startswith("2026-12-01T15:02")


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


def run_cli(*args, url=None):
    """The real command, so everything OpenCV and FFmpeg print is seen too."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SPINDLESAGE_")}
    if url:
        env["SPINDLESAGE_CAMERA_URL"] = url
    command = [sys.executable, "-m", "integrations.camera", *args]
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["--machine", MACHINE, "--source", "rtsp://u:secret@h"],
        ["--machine", MACHINE, "--source=http://u:secret@h/video"],
        ["--machine", MACHINE, "--source", "stream", "rtsp://u:secret@h"],
        ["--source", "stream", "--check", "rtsp://u:secret@h/a.jpg"],
    ],
)
def test_an_address_on_the_command_line_is_refused_and_not_repeated(args):
    code, output = run_cli(*args)
    assert code != 0
    assert "SPINDLESAGE_CAMERA_URL" in output and "secret" not in output


def test_check_says_what_to_do_when_the_camera_cannot_be_reached(tmp_path):
    still = tmp_path / "still.jpg"
    # Nothing listens on port 1 of this computer. Unless silenced, FFmpeg prints the address.
    url = "http://viewer:secret@127.0.0.1:1/stream"
    code, output = run_cli("--source", "stream", "--check", str(still), url=url)
    assert code == 1 and not still.exists()
    assert "Could not connect to the camera" in output and "password" in output
    assert "secret" not in output and "viewer" not in output and "127.0.0.1" not in output


class FakeCapture:
    """Stands in for cv2.VideoCapture. None is a failed read."""

    def __init__(self, frames, opened=True, rate=25.0):
        self.frames, self.opened, self.rate = list(frames), opened, rate

    def isOpened(self):
        return self.opened

    def get(self, _):
        return self.rate

    def read(self):
        time.sleep(0.01)
        frame = self.frames.pop(0) if self.frames else None
        if isinstance(frame, Exception):
            raise frame
        return frame is not None, frame

    def release(self):
        self.opened = False


PICTURE = np.full((100, 200, 3), 120, np.uint8)


def test_check_saves_the_region_and_sends_nothing(tmp_path, monkeypatch, capsys):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.setenv("SPINDLESAGE_CAMERA_URL", "rtsp://viewer:secret@camera/1")
    monkeypatch.delenv("SPINDLESAGE_INGEST_KEY", raising=False)
    monkeypatch.setattr(cli, "urllib_post", lambda *_: pytest.fail("the API was used"))
    # The first read fails, as it often does.
    monkeypatch.setattr(check, "open_live", lambda _: FakeCapture([None, PICTURE, PICTURE]))
    still = tmp_path / "still.png"
    args = ["--source", "stream", "--region", "0,0.5,1,0.5", "--check", str(still)]
    assert cli.main(args) == 0
    output = "".join(capsys.readouterr())
    assert "200 x 100" in output and "25 per second" in output
    assert "secret" not in output and "rtsp" not in output
    saved = cv2.imdecode(np.frombuffer(still.read_bytes(), np.uint8), 1)
    assert saved.shape == PICTURE.shape
    assert tuple(saved[50, 100]) == (0, 0, 255) and tuple(saved[99, 100]) == (0, 0, 255)
    assert (saved[:48] == 120).all() and (saved[60:90, 10:190] == 120).all()


def test_check_failures_are_plain(tmp_path, monkeypatch, capsys):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.setenv("SPINDLESAGE_CAMERA_URL", "rtsp://viewer:secret@camera/1")
    monkeypatch.setattr(check, "WAIT_S", 0.2)
    args = ["--source", "stream", "--check", str(tmp_path / "still.jpg")]
    for capture, message in (
        (FakeCapture([], opened=False), "Could not connect"),
        (FakeCapture([]), "no picture arrived"),
        (FakeCapture([cv2.error("rtsp://viewer:secret@camera/1")]), "Could not connect"),
    ):
        monkeypatch.setattr(check, "open_live", lambda _, capture=capture: capture)
        assert cli.main(args) == 1
        output = "".join(capsys.readouterr())
        assert message in output and "secret" not in output
    for bad in ("still.gif", str(tmp_path / "missing" / "still.jpg")):
        with pytest.raises(SystemExit):
            cli.main(["--source", "stream", "--check", bad])


def test_a_dropped_stream_reconnects(monkeypatch, caplog):
    captures = [
        FakeCapture([PICTURE, None]),  # one failed read
        FakeCapture([RuntimeError("rtsp://viewer:secret@camera/1")]),
        FakeCapture([], opened=False),
        FakeCapture([PICTURE + 1] * 500),
    ]
    monkeypatch.setattr(sources, "open_live", lambda _: captures.pop(0))
    frames = LiveCamera("rtsp://viewer:secret@camera/1", retry_s=0.01).frames(100)
    until = time.monotonic() + 10
    for _, frame in frames:
        if (frame is not None and frame[0, 0, 0] == 121) or time.monotonic() > until:
            break
    frames.close()
    assert captures == [] and frame[0, 0, 0] == 121
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text


def test_rtsp_uses_tcp_only():
    """A local server that offers a stream but refuses every transport."""
    pytest.importorskip("cv2")
    server, transports = socket.create_server(("127.0.0.1", 0)), []
    sdp = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=x\r\nt=0 0\r\nm=video 0 RTP/AVP 96\r\n"
    sdp += "a=rtpmap:96 H264/90000\r\na=control:t1\r\n"

    def serve():
        connection, _ = server.accept()
        with connection:
            while request := connection.recv(4096).decode():
                lines = request.split("\r\n")
                sequence = next(line for line in lines if line.startswith("CSeq"))
                transports.extend(line for line in lines if line.startswith("Transport"))
                status = "461 Unsupported" if request.startswith("SETUP") else "200 OK"
                body = sdp if request.startswith("DESCRIBE") else ""
                reply = f"RTSP/1.0 {status}\r\n{sequence}\r\nPublic: DESCRIBE, SETUP, PLAY\r\n"
                reply += f"Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n\r\n"
                connection.sendall((reply + body).encode())

    threading.Thread(target=serve, daemon=True).start()
    with server:
        assert not open_live(f"rtsp://127.0.0.1:{server.getsockname()[1]}/x").isOpened()
    assert transports and all("TCP" in line for line in transports)


@pytest.mark.parametrize(
    "source, simulated",
    [("stream", False), ("webcam", False), ("simulated", True), ("clip.avi", True)],
)
def test_only_live_video_is_reported_as_real(source, simulated, monkeypatch):
    monkeypatch.setenv("SPINDLESAGE_INGEST_KEY", "k")
    monkeypatch.setenv("SPINDLESAGE_CAMERA_URL", "rtsp://camera/1")
    api = FakeApi()
    monkeypatch.setattr(cli, "urllib_post", lambda *_: api)
    monkeypatch.setattr(LiveCamera, "frames", lambda *_: iter([(0.0, None)]))
    for name in ("simulated_leak", "video_file"):
        monkeypatch.setattr(cli, name, lambda *_: iter([(0.0, None)]))
    assert cli.main(["--machine", MACHINE, "--source", source]) == 0
    assert api.calls[0][1]["simulated"] is simulated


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
    snapshot = f"/leak-alerts/{alert_id}/snapshot"
    assert api("GET", snapshot, "k-view").status_code == 403
    assert base64.b64decode(api("GET", snapshot, "k-tech").json()["jpeg"]) == JPEG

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
    assert api("GET", "/leak-alerts/nope/snapshot", "k-tech").status_code == 404
    assert api("POST", "/leak-alerts/nope/acknowledge", "k-tech", {}).status_code == 404
