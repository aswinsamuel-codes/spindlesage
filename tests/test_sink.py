"""Sending to the API: every connection fault must be retryable, never a crash."""

import json
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from core.telemetry.schema import CncTelemetryReading
from integrations.camera.watcher import LeakWatcher
from integrations.sink import ApiTelemetrySink, SinkError, urllib_post
from intelligence.vision.leak import LeakAlert, Observation


@contextmanager
def loopback(*answers):
    """Answers (status, body) in order, then 200 {}. None closes the connection unanswered."""
    answers, bodies = list(answers), []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            answer = answers.pop(0) if answers else (200, b"{}")
            if answer is None:
                return
            status, body = answer
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield urllib_post(f"http://127.0.0.1:{server.server_port}", "secret-key"), bodies
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "answer", [None, (200, b"<html>sign in</html>"), (200, b"\xff\xfe"), (200, b"[1]")]
)
def test_a_broken_answer_is_retryable(answer):
    with loopback(answer) as (post, _), pytest.raises(SinkError) as caught:
        post("/telemetry", {})
    assert caught.value.retryable
    assert "secret-key" not in str(caught.value) and "sign in" not in str(caught.value)


def test_an_unreachable_api_is_retryable():
    with loopback() as (post, _):
        assert post("/telemetry", {}) == (200, {})
    with pytest.raises(SinkError) as caught:
        post("/telemetry", {})
    assert caught.value.retryable


def test_an_error_page_keeps_its_status():
    with loopback((502, b"<html>"), (422, b'{"detail": "no"}')) as (post, _):
        assert post("/telemetry", {}) == (502, None)
        assert post("/telemetry", {}) == (422, {"detail": "no"})


def test_a_pending_leak_alert_is_sent_after_a_dropped_connection():
    class OneLeak:
        def update(self, frame, now):
            alert = LeakAlert("emergency", 3.0, 12.0) if now == 0 else None
            return Observation("alert", 3.0, alert)

    with loopback(None, None) as (post, bodies):
        watcher = LeakWatcher("cnc-sim-01", post, encode=lambda _: "picture")
        watcher.detector = OneLeak()
        for now in (0, 5, 10):
            watcher.step(now, np.zeros((8, 8, 3), np.uint8))
    sent = [body for body in bodies if "severity" in body]
    assert len(sent) == 2 and sent[0] == sent[1]  # dropped once, then delivered, then done


def test_unset_values_are_left_out_so_older_apis_accept_the_reading():
    calls = []

    def post(path, body):
        calls.append(body["readings"][0])
        return 200, {"accepted": 1}

    values = {
        "machine_id": "cnc-sim-01",
        "timestamp": datetime(2026, 12, 1, tzinfo=UTC),
        "product_type": "M",
        "air_temperature_k": 298.0,
        "process_temperature_k": 308.0,
        "rotational_speed_rpm": 1500.0,
        "torque_nm": 40.0,
        "tool_wear_min": 10.0,
    }
    sink = ApiTelemetrySink(post)
    sink.send([CncTelemetryReading(**values)])
    sink.send([CncTelemetryReading(**values, commanded_speed_rpm=1500)])
    assert set(calls[0]) == set(values)
    assert calls[1]["commanded_speed_rpm"] == 1500
