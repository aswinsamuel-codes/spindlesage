"""Tests for the one-command demo launcher (scripts/demo.py)."""

import signal
import socket
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.services import build_services
from core.event_engine.roles import Role
from core.event_engine.store import OperationsStore
from scripts import demo


@pytest.fixture(autouse=True)
def restore_process_state(monkeypatch, tmp_path):
    """main() changes the current directory and signal handlers; undo both."""
    names = [n for n in ("SIGTERM", "SIGBREAK") if hasattr(signal, n)]
    saved = {n: signal.getsignal(getattr(signal, n)) for n in names}
    monkeypatch.chdir(tmp_path)
    yield
    for name, handler in saved.items():
        signal.signal(getattr(signal, name), handler)


@pytest.fixture
def free_port():
    with socket.socket() as sock:
        sock.bind((demo.HOST, 0))
        return sock.getsockname()[1]


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Run main() without training models or serving; records what it would have used."""
    seen = SimpleNamespace(settings=None, keys=None, analysts=None, address=None)
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("demo", encoding="utf-8")
    temp_root = tmp_path / "temp"
    temp_root.mkdir()

    def fake_services(settings):
        seen.settings = settings
        return SimpleNamespace(store=OperationsStore(settings.db_path))

    def fake_create_app(settings, services, keys, analysts):
        seen.keys, seen.analysts = keys, analysts

    def fake_run(self, sockets):
        seen.address = sockets[0].getsockname()
        assert seen.settings.db_path.exists()
        raise KeyboardInterrupt

    monkeypatch.setattr(demo, "DASHBOARD_DIST", dist)
    monkeypatch.setattr(demo, "build_services", fake_services)
    monkeypatch.setattr(demo, "create_app", fake_create_app)
    monkeypatch.setattr(demo.uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(demo.tempfile, "tempdir", str(temp_root))
    seen.temp_root = temp_root
    return seen


def test_alice_asks_and_only_carol_can_approve(monkeypatch, tmp_path):
    monkeypatch.chdir(demo.REPO_ROOT)
    settings = replace(demo.demo_settings("spindle_overheat", tmp_path), ai4i_path=None)
    services = build_services(settings)
    registry, keys = demo.create_demo_keys()
    client = TestClient(create_app(settings, services, registry))
    alice, carol = ({"X-API-Key": keys[user]} for user in ("alice", "carol"))
    try:
        assert client.get("/me", headers=alice).json()["role"] == Role.TECHNICIAN
        assert client.get("/me", headers=carol).json()["role"] == Role.MAINTENANCE_LEAD

        url = f"/machines/{demo.DEMO_MACHINE}/recommendations"
        approval_id = client.post(url, headers=alice).json()["approvals"][0]["id"]
        approve = f"/approvals/{approval_id}/approve"
        assert client.post(approve, headers=alice).status_code == 403
        assert client.post(approve, headers=carol).json()["status"] == "approved"
        assert client.get("/audit/verify", headers=carol).json()["ok"] is True
    finally:
        services.store.close()


def test_environment_cannot_redirect_to_real_data_or_paid_engine(
    launched, free_port, monkeypatch, tmp_path, capsys
):
    real = tmp_path / "real"
    monkeypatch.setenv("SPINDLESAGE_DATA_DIR", str(real))
    monkeypatch.setenv("SPINDLESAGE_DB_PATH", str(real / "real.db"))
    monkeypatch.setenv("SPINDLESAGE_API_KEYS_FILE", str(real / "keys.json"))
    monkeypatch.setenv("SPINDLESAGE_ENGINE", "claude")
    monkeypatch.setenv("SPINDLESAGE_SOUND_PROVIDERS", "claude,openai")
    monkeypatch.setenv("SPINDLESAGE_TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("SPINDLESAGE_TELEGRAM_CHAT_ID", "42")

    assert demo.main(["--port", str(free_port)]) == 0

    assert launched.settings.engine == "rules"
    assert launched.analysts == {} and launched.settings.sound_providers == ()
    assert launched.settings.telegram_bot_token is None
    assert launched.settings.db_path.is_relative_to(launched.temp_root)
    assert launched.settings.api_keys_file.is_relative_to(launched.temp_root)
    assert launched.address == ("127.0.0.1", free_port)
    assert not real.exists()
    assert list(launched.temp_root.iterdir()) == []  # deleted on Ctrl+C
    assert "Demo data deleted" in capsys.readouterr().out


def test_each_key_is_printed_once_to_stdout_only(launched, free_port, capsys, caplog):
    demo.main(["--port", str(free_port)])
    out, err = capsys.readouterr()
    keys = [word for word in out.split() if word.startswith("ss_")]
    assert [launched.keys.authenticate(k).user_id for k in keys] == ["alice", "carol"]
    assert "TEMPORARY" in out
    assert "ss_" not in err + caplog.text
    out.encode("ascii")  # prints on any Windows console


def test_the_note_about_approvals_is_true_for_every_scenario(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(demo.REPO_ROOT)
    for scenario in demo.SCENARIOS:
        settings = replace(
            demo.demo_settings(scenario, tmp_path), db_path=":memory:", ai4i_path=None
        )
        registry, keys = demo.create_demo_keys()
        client = TestClient(create_app(settings, build_services(settings), registry, analysts={}))
        url = f"/machines/{demo.DEMO_MACHINE}/recommendations"
        approvals = client.post(url, headers={"X-API-Key": keys["alice"]}).json()["approvals"]
        demo.print_instructions(8000, scenario, keys)
        says_none = "no approval request" in capsys.readouterr().out
        assert says_none == (approvals == []), scenario


def test_missing_dashboard_shows_build_command(monkeypatch, tmp_path):
    monkeypatch.setattr(demo, "DASHBOARD_DIST", tmp_path / "missing" / "dist")
    with pytest.raises(SystemExit, match="npm ci && npm run build"):
        demo.main([])


def test_busy_port_suggests_another(launched):
    with socket.socket() as other:
        other.bind((demo.HOST, 0))
        other.listen()
        port = other.getsockname()[1]
        with pytest.raises(SystemExit, match=rf"Port {port} is busy[\s\S]*--port"):
            demo.main(["--port", str(port)])
    assert launched.settings is None


def test_missing_dataset_is_explained(launched, free_port, monkeypatch, tmp_path, capsys):
    real_settings = demo.demo_settings
    monkeypatch.setattr(
        demo, "demo_settings", lambda *a: replace(real_settings(*a), ai4i_path=tmp_path / "no.csv")
    )
    assert demo.main(["--port", str(free_port)]) == 0
    out = capsys.readouterr().out
    assert "without the failure-risk model" in out
    assert "datasets/download_scripts/download_ai4i.py" in out


def test_unknown_scenario_lists_valid_ones(capsys):
    with pytest.raises(SystemExit):
        demo.main(["--scenario", "nope"])
    err = capsys.readouterr().err
    assert all(name in err for name in demo.SCENARIOS)


def test_failed_cleanup_is_reported(launched, free_port, monkeypatch, capsys):
    def locked(path):
        raise PermissionError("file in use")

    monkeypatch.setattr(demo.shutil, "rmtree", locked)
    monkeypatch.setattr(demo.time, "sleep", lambda s: None)
    assert demo.main(["--port", str(free_port)]) == 1
    out, err = capsys.readouterr()
    assert "Could not delete" in err and "file in use" in err
    assert "Demo data deleted" not in out
