"""Phone alerts: the outbox with a fake clock and sender, and the Telegram sender against a
server on this computer. Nothing here contacts Telegram."""

import json
import logging
import threading
import time
import traceback
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.auth import ApiKeyRegistry
from apps.api.services import build_services
from apps.api.settings import Settings
from apps.api.telegram import API, TelegramSender
from core.event_engine import notifications
from core.event_engine.approvals import ApprovalService
from core.event_engine.leaks import LeakAlertService
from core.event_engine.notifications import Outbox, SendError
from core.event_engine.roles import Principal, Role
from core.event_engine.store import OperationsStore

MACHINE = "cnc-sim-01"
CAMERA = Principal("camera", Role.INGEST)
TECH = Principal("alice", Role.TECHNICIAN)
TOKEN, CHAT = "123456:SECRET-token_x", "-100987654"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 14, 2, tzinfo=UTC)

    def __call__(self):
        return self.now


class Phone:
    """A fake sender. Errors in `failures` are raised first, one per call."""

    def __init__(self):
        self.texts, self.failures, self.calls = [], [], 0

    def __call__(self, text):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        self.texts.append(text)


class Site:
    def __init__(self, path=":memory:", clock=None, phone=None, **options):
        self.clock, self.phone = clock or Clock(), phone or Phone()
        self.store = OperationsStore(path)
        self.outbox = Outbox(self.store, self.phone, self.clock, **options)
        self.leaks = LeakAlertService(self.store, self.clock, self.outbox)

    def leak(self, severity="emergency", simulated=False, machine=MACHINE, who=CAMERA):
        return self.leaks.report(
            machine, who, severity=severity, area_percent=3, seconds_visible=9,
            simulated=simulated, snapshot=b"PICTURE",
        )  # fmt: skip

    def run(self, minutes=0.0, step_s=5):
        """Tick now, then every few seconds for this long."""
        self.outbox.tick()
        for _ in range(int(minutes * 60 / step_s)):
            self.clock.now += timedelta(seconds=step_s)
            self.outbox.tick()

    def rows(self, status=None):
        rows = self.store._conn.execute("SELECT * FROM notifications ORDER BY created_utc")
        return [dict(r) for r in rows if status in (None, r["status"])]


@pytest.fixture
def site():
    return Site()


# -- what is sent ---------------------------------------------------------------------


def test_the_message_says_little_and_never_overclaims(site):
    site.leak()
    site.leak("warning", simulated=True, machine="cnc-sim-02")
    site.run()
    assert site.phone.texts == [
        "Possible leak, EMERGENCY, cnc-sim-01, 14:02 UTC. Experimental, go and check.",
        "SIMULATED. Possible leak, WARNING, cnc-sim-02, 14:02 UTC. Experimental, go and check.",
    ]


def test_nothing_is_stored_when_the_alert_is_not(site, monkeypatch):
    def broken(*args, **kwargs):
        assert site.rows()  # the message was already written in this transaction
        raise RuntimeError("disk full")

    monkeypatch.setattr(site.store, "append_audit", broken)
    with pytest.raises(RuntimeError):
        site.leak()
    assert site.rows() == [] and site.store.list_leak_alerts() == []


def test_reminders_until_somebody_acknowledges(site):
    alert_id = site.leak()["id"]
    site.run(minutes=11)
    assert len(site.phone.texts) == 3
    assert site.phone.texts[1].startswith("Still open: possible leak, EMERGENCY, cnc-sim-01, 14:07")
    site.leaks.acknowledge(alert_id, TECH, None)
    site.run(minutes=60)
    assert len(site.phone.texts) == 3


def test_reminders_slow_down_after_an_hour(site):
    site.leak()
    site.run(minutes=59)
    assert len(site.phone.texts) == 12  # at 0, 5, ... 55
    site.run(minutes=61)
    assert len(site.phone.texts) == 14  # and at 60 or later, 30 minutes apart
    keys = [r["dedupe_key"].rsplit(":", 1)[1] for r in site.rows()]
    assert sorted(map(int, keys)) == list(range(14))


def test_a_warning_is_sent_once_and_again_when_it_gets_worse(site):
    site.leak("warning", simulated=True)
    site.leak("warning", simulated=True)
    site.run(minutes=20)
    assert len(site.phone.texts) == 1
    site.leak("emergency", simulated=True)
    site.run()
    assert len(site.phone.texts) == 2 and "EMERGENCY" in site.phone.texts[1]
    site.leak("warning", simulated=False)  # the real camera sees it too
    site.run()
    assert len(site.phone.texts) == 3 and "SIMULATED" not in site.phone.texts[2]


def test_a_simulation_that_turns_real_while_sending_fails_is_one_real_message(site):
    site.phone.failures = [SendError("unreachable")]
    site.leak(simulated=True)
    site.run()  # the simulated emergency is waiting for a retry
    site.leak(simulated=False)  # the real camera sees it now
    site.run(minutes=1)
    assert site.phone.texts == [
        "Possible leak, EMERGENCY, cnc-sim-01, 14:02 UTC. Experimental, go and check."
    ]


def test_the_first_real_message_after_simulated_ones_is_not_a_reminder(site):
    site.leak(simulated=True)
    site.run()
    site.leak(simulated=False)
    site.run()
    assert site.phone.texts[0].startswith("SIMULATED. Possible leak")
    assert site.phone.texts[1].startswith("Possible leak, EMERGENCY")


def test_handled_alerts_are_cancelled_before_sending(site):
    site.phone.failures = [SendError("unreachable")]
    alert_id = site.leak()["id"]
    site.run()
    site.leaks.acknowledge(alert_id, TECH, None)
    site.run(minutes=1)
    assert [r["status"] for r in site.rows()] == ["cancelled"] and site.phone.texts == []


# -- cameras --------------------------------------------------------------------------


def test_a_camera_problem_is_reported_once_per_episode(site):
    def watch(state, minutes):
        for _ in range(int(minutes * 6)):
            site.leaks.camera_seen(MACHINE, state, False)
            site.outbox.tick()
            site.clock.now += timedelta(seconds=10)

    watch("clear", 5)
    watch("view_blocked", 0.8)
    watch("clear", 5)
    assert site.phone.texts == []  # too short to matter
    watch("view_blocked", 10)
    (text,) = site.phone.texts
    assert text.startswith("Camera view blocked, WARNING, cnc-sim-01,")
    assert "Leaks are not being watched" in text
    watch("clear", 1)
    watch("no_video", 3)
    assert len(site.phone.texts) == 2 and "No video" in site.phone.texts[1]
    site.run(minutes=30)
    assert len(site.phone.texts) == 3 and "Camera offline" in site.phone.texts[2]


def test_a_restart_does_not_report_every_camera(tmp_path):
    path = tmp_path / "ops.db"
    first = Site(path)
    for machine in ("cnc-sim-01", "cnc-sim-02"):
        first.leaks.camera_seen(machine, "clear", False)
    first.store.close()
    first.clock.now += timedelta(minutes=30)
    second = Site(path, first.clock)
    second.run(minutes=0.5)
    second.leaks.camera_seen("cnc-sim-01", "clear", False)
    second.run(minutes=0.5)
    (text,) = second.phone.texts
    assert "cnc-sim-02" in text


def test_the_hourly_cap_never_holds_an_emergency(site):
    site.clock.now += timedelta(minutes=2)
    for n in range(30):
        site.leaks.camera_seen(f"m-{n:02}", "clear", False)
    site.run(minutes=2)  # they all go silent
    assert len(site.phone.texts) == 20 and site.outbox.status()["held"] == 10
    alert_id = site.leak()["id"]
    site.run()
    assert "EMERGENCY" in site.phone.texts[-1]
    site.leaks.acknowledge(alert_id, TECH, None)
    site.run(minutes=130, step_s=30)
    assert len(site.phone.texts) == 22
    assert "held back 10 less urgent messages" in site.phone.texts[-1]
    assert len(site.rows("held")) == 10 and site.outbox.status()["held"] == 0


# -- failures -------------------------------------------------------------------------


def test_retries_until_it_works(site, caplog):
    site.phone.failures = [SendError("unreachable")] * 3
    site.leak("warning")
    site.run()
    assert site.outbox.status()["last_error"] == "unreachable"
    site.run(minutes=1, step_s=1)
    (row,) = site.rows()
    assert row["status"] == "sent" and row["attempts"] == 4 and row["last_error"] is None
    sent = datetime.fromisoformat(row["sent_utc"]) - datetime.fromisoformat(row["created_utc"])
    assert sent.total_seconds() == 5 + 10 + 20
    status = site.outbox.status()
    assert status["last_error"] is None and status["last_sent_utc"] == row["sent_utc"]


def test_emergencies_never_give_up_and_others_do_after_a_day(site):
    site.phone.failures = [SendError("server_error")] * 100_000
    site.leak()
    site.leak("warning", machine="cnc-sim-02")
    site.run()
    assert site.outbox.status()["failing"] is False  # not late yet
    site.run(minutes=2)
    assert site.outbox.status()["failing"] is True
    site.run(minutes=24 * 60 + 5, step_s=120)
    status = site.outbox.status()
    assert (status["queued"], status["failed"]) == (1, 1)
    site.phone.failures = []
    site.run(minutes=6)
    # Only one message had piled up in a day.
    assert len(site.phone.texts) == 1 and "2026-12-01 14:02 UTC" in site.phone.texts[0]
    assert site.outbox.status()["failed"] == 1
    site.run(minutes=24 * 60, step_s=600)
    assert site.outbox.status()["failed"] == 0  # an old failure does not warn forever


def test_wrong_settings_are_visible_and_keep_emergencies(site):
    site.phone.failures = [SendError("token_refused", config=True)] * 2
    site.leak()
    site.leak("warning", machine="cnc-sim-02")
    site.run()
    site.run(minutes=0.05, step_s=1)
    status = site.outbox.status()
    assert status["last_error"] == "token_refused" and status["failing"] is True
    assert [r["severity"] for r in site.rows("failed")] == ["warning"]
    site.run(minutes=1)
    assert len(site.phone.texts) == 1 and "EMERGENCY" in site.phone.texts[0]


def test_a_rate_limit_stops_every_message_for_that_long(site):
    site.phone.failures = [SendError("rate_limited", retry_after_s=40)]
    site.leak()
    site.leak("warning", machine="cnc-sim-02")
    site.run()
    site.run(minutes=39 / 60, step_s=1)
    assert site.phone.calls == 1
    site.run(minutes=1 / 60, step_s=1)
    assert len(site.phone.texts) == 2


def test_a_queued_emergency_is_sent_after_a_restart(tmp_path):
    first = Site(tmp_path / "ops.db")
    first.leak()
    first.store.close()
    second = Site(tmp_path / "ops.db", first.clock)
    second.run()
    assert len(second.phone.texts) == 1


def test_sending_does_not_hold_the_database(site):
    def slow(text):
        done = threading.Event()

        def other():
            site.store.list_leak_alerts()
            done.set()

        threading.Thread(target=other, daemon=True).start()
        assert done.wait(5)

    site.outbox._send = slow
    site.leak()
    site.run()
    assert site.rows()[0]["status"] == "sent"


def test_the_worker_survives_and_shows_its_own_errors(site, monkeypatch, caplog):
    monkeypatch.setattr(notifications, "TICK_S", 0.01)
    tick, broken = site.outbox.tick, threading.Event()

    def bad_tick():
        broken.set()
        raise RuntimeError(TOKEN)

    monkeypatch.setattr(site.outbox, "tick", bad_tick)
    site.outbox.start()
    try:
        assert broken.wait(5)
        wait_for(lambda: site.outbox.status()["last_error"] == "internal_error")
        assert site.outbox.status()["failing"] is True and TOKEN not in caplog.text
        monkeypatch.setattr(site.outbox, "tick", tick)
        site.leak()
        wait_for(lambda: site.phone.texts)
        wait_for(lambda: site.outbox.status()["last_error"] is None)
    finally:
        site.outbox.stop()
    assert not site.outbox._thread.is_alive()


def wait_for(condition):
    until = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < until, "timed out"
        time.sleep(0.01)


# -- the Telegram sender --------------------------------------------------------------


@pytest.fixture
def telegram():
    """A server on this computer. Set `reply` to (status, body, headers)."""
    state = SimpleNamespace(reply=(200, {"ok": True}, {}), requests=[])

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            length = int(self.headers.get("Content-Length", 0))
            state.requests.append((self.command, self.path, self.rfile.read(length)))
            status, body, headers = state.reply
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            for name, value in {"Content-Length": str(len(data)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    state.send = TelegramSender(TOKEN, CHAT, api=state.url, timeout_s=5)
    yield state
    server.shutdown()
    server.server_close()


def test_sends_plain_text_to_the_chat(telegram):
    telegram.send("Possible leak & <b>")
    ((method, path, body),) = telegram.requests
    assert (method, path) == ("POST", f"/bot{TOKEN}/sendMessage")
    assert json.loads(body) == {"chat_id": CHAT, "text": "Possible leak & <b>"}
    assert API == "https://api.telegram.org"


@pytest.mark.parametrize(
    "status, body, category, config, wait",
    [
        (401, {"ok": False, "description": "Unauthorized"}, "token_refused", True, None),
        (404, {"ok": False}, "token_refused", True, None),
        (403, {"ok": False}, "chat_refused", True, None),
        (400, {"ok": False, "description": "chat not found"}, "chat_refused", True, None),
        (429, {"parameters": {"retry_after": 17}}, "rate_limited", False, 17),
        (429, {"parameters": {"retry_after": 10**12}}, "rate_limited", False, 86400),
        (429, {"parameters": {"retry_after": -1}}, "rate_limited", False, None),
        (429, b"[]", "rate_limited", False, None),
        (502, b"<html>", "server_error", False, None),
        (200, {"ok": False}, "unexpected_reply", False, None),
        (200, b"<html>sign in</html>", "unexpected_reply", False, None),
    ],
)
def test_replies_become_fixed_words(telegram, status, body, category, config, wait):
    telegram.reply = (status, body, {})
    with pytest.raises(SendError) as caught:
        telegram.send("x")
    error = caught.value
    assert (error.category, error.config, error.retry_after_s) == (category, config, wait)
    assert_no_secret(error)


def assert_no_secret(error):
    assert error.__cause__ is None and error.__context__ is None
    text = "".join(traceback.format_exception(error)) + repr(error) + repr(vars(error))
    assert "SECRET" not in text and CHAT not in text


def test_redirects_are_not_followed(telegram):
    telegram.reply = (302, b"", {"Location": f"{telegram.url}/elsewhere"})
    with pytest.raises(SendError, match="unexpected_reply") as caught:
        telegram.send("x")
    assert len(telegram.requests) == 1
    assert_no_secret(caught.value)


def test_an_unreachable_server_does_not_leak_the_address():
    # Port 1 refuses; the second address makes http.client itself complain about the URL.
    for sender in (
        TelegramSender(TOKEN, CHAT, api="http://127.0.0.1:1", timeout_s=2),
        TelegramSender(f"{TOKEN} \n", CHAT, api="http://127.0.0.1:1", timeout_s=2),
    ):
        with pytest.raises(SendError, match="unreachable") as caught:
            sender("x")
        assert_no_secret(caught.value)
        assert "SECRET" not in repr(sender)


# -- settings -------------------------------------------------------------------------


@pytest.fixture
def env(monkeypatch):
    def set_env(token=None, chat=None, **others):
        given = {
            "SPINDLESAGE_TELEGRAM_BOT_TOKEN": token,
            "SPINDLESAGE_TELEGRAM_CHAT_ID": chat,
            **others,
        }
        for name, value in given.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

    return set_env


def test_defaults(env):
    env()
    settings = Settings.from_env()
    assert settings.telegram_bot_token is None and settings.telegram_chat_id is None
    assert (settings.snapshot_days, settings.sound_ai_per_hour) == (30, 20)
    assert settings.alert_repeat_min == 5 and settings.sound_providers == ()


def test_both_telegram_settings_or_none(env):
    env(TOKEN + "\r\n", CHAT)
    settings = Settings.from_env()
    assert settings.telegram_bot_token == TOKEN
    assert "SECRET" not in repr(settings) and CHAT not in repr(settings)
    for token, chat, message in (
        (TOKEN, None, "SPINDLESAGE_TELEGRAM_CHAT_ID is missing"),
        (None, CHAT, "SPINDLESAGE_TELEGRAM_BOT_TOKEN is missing"),
        ("SECRET/../x", CHAT, "not a bot token"),
        (TOKEN, "@SECRETchannel", "must be a number"),
    ):
        env(token, chat)
        with pytest.raises(ValueError, match=message) as caught:
            Settings.from_env()
        assert "SECRET" not in str(caught.value) and CHAT not in str(caught.value)


@pytest.mark.parametrize(
    "name, value",
    [
        ("SPINDLESAGE_ALERT_REPEAT_MIN", "0"),
        ("SPINDLESAGE_ALERT_REPEAT_MIN", "61"),
        ("SPINDLESAGE_SNAPSHOT_DAYS", "-1"),
        ("SPINDLESAGE_SNAPSHOT_DAYS", "soon"),
        ("SPINDLESAGE_SOUND_AI_PER_HOUR", "-1"),
    ],
)
def test_bad_numbers_name_the_setting(env, name, value):
    env(**{name: value})
    with pytest.raises(ValueError, match=name):
        Settings.from_env()


def test_unknown_sound_provider_stops_the_start(env, built):
    env(SPINDLESAGE_SOUND_PROVIDERS=" Claude , gemini")
    settings = replace(Settings.from_env(), db_path=":memory:", ai4i_path=None)
    with pytest.raises(ValueError, match="gemini"):
        create_app(settings, built, ApiKeyRegistry())


# -- through the API ------------------------------------------------------------------

KEYS = {
    "k-cam": ("camera", Role.INGEST),
    "k-view": ("vera", Role.VIEWER),
    "k-tech": ("alice", Role.TECHNICIAN),
    "k-lead": ("carol", Role.MAINTENANCE_LEAD),
    "k-admin": ("root", Role.ADMIN),
}
OFF = Settings(db_path=":memory:", ai4i_path=None)


@pytest.fixture(scope="module")
def built():
    return build_services(replace(OFF, demo_scenario="torque_spike"))


def make_app(built, settings=OFF, **options):
    store = OperationsStore()
    services = replace(built, store=store, approvals=ApprovalService(store))
    return create_app(settings, services, ApiKeyRegistry.from_plain_keys(KEYS), **options), store


def headers(key):
    return {"X-API-Key": key}


def count(store):
    return store._conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]


def test_off_means_no_thread_and_no_rows(built):
    app, store = make_app(built)
    with TestClient(app) as client:
        assert "phone-alerts" not in [t.name for t in threading.enumerate()]
        client.post(f"/machines/{MACHINE}/recommendations", headers=headers("k-tech"))
        assert count(store) == 0
        status = client.get("/notifications/status", headers=headers("k-view")).json()
        assert status == {
            "enabled": False, "channel": "telegram", "queued": 0, "held": 0, "failed": 0,
            "failing": False, "last_sent_utc": None, "last_error": None,
        }  # fmt: skip
        test = client.post("/notifications/test", headers=headers("k-lead"))
        assert test.status_code == 409


def test_an_urgent_recommendation_is_sent_until_it_is_decided(built):
    phone = Phone()
    app, store = make_app(built, send_alert=phone)
    client, outbox = TestClient(app), app.state.services.approvals.outbox
    url = f"/machines/{MACHINE}/recommendations"
    first = client.post(url, headers=headers("k-tech")).json()
    assert [a["urgency"] for a in first["approvals"]] == ["immediate"]
    outbox.tick()
    outbox.tick()
    (text,) = phone.texts
    assert text.startswith("SIMULATED. Urgent approval waiting, cnc-sim-01, ")
    second = client.post(url, headers=headers("k-tech")).json()["approvals"][0]["id"]
    client.post(f"/approvals/{second}/approve", headers=headers("k-lead"))
    outbox.tick()
    assert len(phone.texts) == 1
    client.post("/machines/cnc-sim-02/recommendations", headers=headers("k-tech"))  # healthy
    assert count(store) == 2


def test_who_may_send_a_test_message(built):
    phone = Phone()
    app, store = make_app(built, send_alert=phone)
    client = TestClient(app)
    for key in ("k-cam", "k-view", "k-tech", "k-admin"):
        assert client.post("/notifications/test", headers=headers(key)).status_code == 403
    assert client.get("/notifications/status", headers=headers("k-cam")).status_code == 403
    codes = [
        client.post("/notifications/test", headers=headers("k-lead")).status_code for _ in range(4)
    ]
    assert codes == [202, 202, 202, 429]
    app.state.services.approvals.outbox.tick()
    assert len(phone.texts) == 3 and "test message" in phone.texts[0]
    events = store.audit_events()
    assert [e["action"] for e in events] == ["notification.test_requested"] * 3
    assert store.verify_audit_chain().ok


def test_the_token_never_leaves_the_server(built, telegram, monkeypatch, caplog):
    """The real sender, worker and API, with a server that refuses the token."""
    monkeypatch.setattr(notifications, "TICK_S", 0.01)
    monkeypatch.setattr("apps.api.telegram.API", telegram.url)
    monkeypatch.setattr(TelegramSender.__init__, "__defaults__", (telegram.url, 5))
    telegram.reply = (401, {"ok": False, "description": f"bad {TOKEN}"}, {})
    caplog.set_level(logging.DEBUG)
    settings = replace(OFF, telegram_bot_token=TOKEN, telegram_chat_id=CHAT)
    app, store = make_app(built, settings)
    seen = []
    with TestClient(app) as client:
        seen.append(client.post("/notifications/test", headers=headers("k-lead")).text)

        def status():
            reply = client.get("/notifications/status", headers=headers("k-view"))
            seen.append(reply.text)
            return reply.json()

        wait_for(lambda: status()["last_error"] == "token_refused")
        assert status()["failing"] is True
        seen += [client.get("/health").text, client.get("/audit", headers=headers("k-lead")).text]
        seen += [str(dict(r)) for r in store._conn.execute("SELECT * FROM notifications")]
    assert telegram.requests  # it was really used
    assert "token_refused" in caplog.text
    everything = "".join(seen) + caplog.text + repr(settings) + repr(app.state.services)
    assert "SECRET" not in everything and CHAT not in everything
    assert "phone-alerts" not in [t.name for t in threading.enumerate()]


def test_telegram_can_only_be_sent_to(built):
    app, _ = make_app(built)
    paths = {r.path for r in app.routes if "notification" in getattr(r, "path", "")}
    assert paths == {"/notifications/status", "/notifications/test"}
    source = (notifications.__file__, TelegramSender.__module__.replace(".", "/") + ".py")
    for path in source:
        with open(path, encoding="utf-8") as file:
            text = file.read()
        for word in (
            "getUpdates",
            "setWebhook",
            "reply_markup",
            "integrations.",
            "paho",
            "asyncua",
        ):
            assert word not in text
