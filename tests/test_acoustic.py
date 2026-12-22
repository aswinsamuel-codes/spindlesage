"""Machine sound: measurements, the two AI providers (never over the network) and the API."""

import base64
import io
import json
import struct
import wave
import zlib
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.auth import ApiKeyRegistry
from apps.api.security import MAX_BODY_BYTES
from apps.api.services import build_services
from apps.api.settings import Settings
from core.event_engine.roles import Role
from intelligence.acoustic.analysts import (
    AcousticInput,
    AnalystError,
    AnalystReply,
    ClaudeAnalyst,
    OpenAIAnalyst,
    default_analysts,
    parse_assessment,
)
from intelligence.acoustic.features import AudioError, measure, read_wav, spectrogram_png

RATE = 16000
REPLY = {
    "assessment": "possible_anomaly",
    "confidence": "high",
    "summary": "There are repeated knocks.",
    "observations": [{"statement": "Impulsive sound.", "measurements": ["crest_factor"]}],
    "possible_causes": ["Bearing wear"],
    "suggested_checks": ["Lock out, then check the bearing"],
    "limitations": ["No reference"],
}


def tone(hz=1000.0, seconds=2.0, amplitude=0.5):
    return amplitude * np.sin(2 * np.pi * hz * np.arange(int(seconds * RATE)) / RATE)


def wav(samples, rate=RATE, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(channels)
        f.setsampwidth(width)
        f.setframerate(rate)
        f.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()


def b64(data):
    return base64.b64encode(data).decode()


def item(reference=False):
    clip = read_wav(wav(tone()))
    m, png = measure(clip), spectrogram_png(clip)
    return AcousticInput("VMC-500", m, png, m if reference else None, png if reference else None)


# -- measurements ---------------------------------------------------------------------


def test_a_pure_tone_is_measured_correctly():
    m = measure(read_wav(wav(tone())))
    assert m["duration_s"] == 2.0
    assert m["level_dbfs"] == pytest.approx(-9.0, abs=0.1)  # 0.5 / sqrt(2)
    assert m["crest_factor"] == pytest.approx(1.41, abs=0.01)
    assert m["kurtosis"] == pytest.approx(1.5, abs=0.01)
    assert m["strongest_tones"][0]["frequency_hz"] == pytest.approx(1000, abs=16)
    assert m["strongest_tones"][0]["level_db"] == pytest.approx(-6.0, abs=0.5)
    assert m["spectral_centroid_hz"] == pytest.approx(1000, abs=16)
    assert sum(m["band_energy_percent"].values()) == pytest.approx(100, abs=0.5)
    assert m["warnings"] == []


def test_knocks_raise_crest_factor_and_kurtosis():
    knocking = tone(amplitude=0.05)
    knocking[::4000] = 0.9
    m = measure(read_wav(wav(knocking)))
    assert m["crest_factor"] > 5 and m["kurtosis"] > 10


def test_silence_and_clipping_are_flagged():
    silent = measure(read_wav(wav(np.zeros(RATE * 2))))
    assert "silent" in silent["warnings"][0]
    json.dumps(silent, allow_nan=False)
    assert "clipped" in measure(read_wav(wav(tone(amplitude=3))))["warnings"][0]


@pytest.mark.parametrize(
    "data, message",
    [
        (b"not audio", "not a readable"),
        (wav(tone())[:30], "not a readable"),
        (wav(tone(seconds=0.5)), "at least 1 second"),
        (wav(tone(seconds=11)), "10 seconds or shorter"),
        (wav(tone(), channels=2), "mono"),
        (wav(tone(), rate=4000), "sample rate"),
    ],
)
def test_bad_recordings_are_rejected(data, message):
    with pytest.raises(AudioError, match=message):
        read_wav(data)


def test_spectrogram_is_a_valid_png_with_the_tone_in_the_right_row():
    png = spectrogram_png(read_wav(wav(tone(2000))))
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    size = struct.unpack(">I", png[33:37])[0]
    rows = np.frombuffer(zlib.decompress(png[41 : 41 + size]), np.uint8).reshape(height, width + 1)
    brightest = rows[:, 1:].mean(axis=1).argmax()
    assert (height - 1 - brightest) * RATE / 1024 == pytest.approx(2000, abs=16)


# -- reply checks ---------------------------------------------------------------------


def test_high_confidence_needs_a_reference():
    assert parse_assessment(json.dumps(REPLY), item()).confidence == "medium"
    assert parse_assessment(json.dumps(REPLY), item(reference=True)).confidence == "high"


@pytest.mark.parametrize("cited", ["bearing_temperature", "reference.crest_factor", "crest"])
def test_made_up_measurements_are_rejected(cited):
    reply = {**REPLY, "observations": [{"statement": "x", "measurements": [cited]}]}
    with pytest.raises(AnalystError, match="do not exist"):
        parse_assessment(json.dumps(reply), item())


def test_nested_measurements_can_be_cited():
    cited = ["band_energy_percent.0-250 Hz", "strongest_tones[0]"]
    reply = {**REPLY, "observations": [{"statement": "x", "measurements": cited}]}
    parse_assessment(json.dumps(reply), item())


def test_an_anomaly_without_observations_is_rejected():
    reply = {**REPLY, "observations": []}
    with pytest.raises(AnalystError, match="without evidence"):
        parse_assessment(json.dumps(reply), item(reference=True))
    calm = {**reply, "assessment": "no_clear_anomaly"}
    assert parse_assessment(json.dumps(calm), item()).observations == []


@pytest.mark.parametrize("text", [None, "", "not json", "{}"])
def test_malformed_replies_are_rejected(text):
    with pytest.raises(AnalystError, match="expected format"):
        parse_assessment(text, item())


# -- providers: the real SDKs, with the HTTP layer replaced ---------------------------


def claude(status, body, seen=None):
    anthropic = pytest.importorskip("anthropic")
    import httpx2

    def handle(request):
        if seen is not None:
            seen.append((request, json.loads(request.content)))
        return httpx2.Response(status, json=body)

    client = anthropic.Anthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return ClaudeAnalyst(client)


def claude_body(text, stop="end_turn", model="claude-opus-5-5"):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 900, "output_tokens": 40},
    }


def test_claude_gets_pictures_and_numbers_but_no_audio():
    seen = []
    reply = claude(200, claude_body(json.dumps(REPLY)), seen).assess(item(reference=True))
    result = reply.assessment
    assert result.assessment == "possible_anomaly"
    _, body = seen[0]
    kinds = [part["type"] for part in body["messages"][0]["content"]]
    assert kinds == ["image", "image", "text"]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "crest_factor" in body["messages"][0]["content"][-1]["text"]


@pytest.mark.parametrize(
    "status, body, message",
    [
        (401, {"error": {"type": "authentication_error", "message": "SECRET"}}, "credentials"),
        (429, {"error": {"type": "rate_limit_error", "message": "SECRET"}}, "rate limit"),
        (500, {"error": {"type": "api_error", "message": "SECRET"}}, "error 500"),
        (200, claude_body("", "refusal"), "declined"),
        (200, claude_body("{", "max_tokens"), "cut off"),
    ],
)
def test_claude_failures_are_safe_messages(status, body, message):
    with pytest.raises(AnalystError, match=message) as caught:
        claude(status, body).assess(item())
    assert "SECRET" not in str(caught.value)


USAGE = {"served_model": "claude-fallback", "input_tokens": 900, "output_tokens": 40}


def test_claude_usage_names_the_model_that_answered():
    body = claude_body(json.dumps(REPLY), model="claude-fallback")
    assert claude(200, body).assess(item()).usage == USAGE


@pytest.mark.parametrize(
    "text, stop",
    [("{", "max_tokens"), ("", "refusal"), ("not json", "end_turn")],
)
def test_a_billed_claude_call_that_failed_keeps_its_usage(text, stop):
    with pytest.raises(AnalystError) as caught:
        claude(200, claude_body(text, stop, "claude-fallback")).assess(item())
    assert caught.value.usage == USAGE


def test_a_refused_claude_call_has_no_usage():
    with pytest.raises(AnalystError) as caught:
        claude(500, {"error": {"type": "api_error", "message": "x"}}).assess(item())
    assert caught.value.usage is None


def fake_openai(status, body, seen=None):
    openai = pytest.importorskip("openai")
    import httpx2

    def handle(request):
        if seen is not None:
            seen.append((request, json.loads(request.content)))
        return httpx2.Response(status, json=body)

    client = openai.OpenAI(
        api_key="test",
        base_url="http://local.test/v1",
        max_retries=0,
        http_client=openai.DefaultHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return OpenAIAnalyst(client, model="some-model")


def openai_body(content, finish="stop", refusal=None):
    message = {"role": "assistant", "content": content, "refusal": refusal}
    return {
        "id": "c1",
        "object": "chat.completion",
        "created": 1,
        "model": "some-model",
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
    }


def test_openai_uses_the_configured_server_and_model():
    seen = []
    reply = fake_openai(200, openai_body(json.dumps(REPLY)), seen).assess(item())
    assert reply.assessment.summary == REPLY["summary"]
    # This server did not report tokens.
    assert reply.usage == {
        "served_model": "some-model",
        "input_tokens": None,
        "output_tokens": None,
    }
    request, body = seen[0]
    assert str(request.url) == "http://local.test/v1/chat/completions"
    assert body["model"] == "some-model"
    assert [part["type"] for part in body["messages"][1]["content"]] == ["text", "image_url"]
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_completion_tokens"] == 16000  # caps the cost of one call


@pytest.mark.parametrize(
    "status, body, message",
    [
        (401, {"error": {"message": "SECRET"}}, "credentials"),
        (429, {"error": {"message": "SECRET"}}, "rate limit"),
        (400, {"error": {"message": "SECRET"}}, "error 400"),
        (200, openai_body(None, refusal="no"), "declined"),
        (200, openai_body("{", "length"), "cut off"),
        (200, {**openai_body(""), "choices": []}, "empty"),
    ],
)
def test_openai_failures_are_safe_messages(status, body, message):
    with pytest.raises(AnalystError, match=message) as caught:
        fake_openai(status, body).assess(item())
    assert "SECRET" not in str(caught.value)


def test_a_cut_off_openai_reply_keeps_its_usage():
    tokens = {"prompt_tokens": 900, "completion_tokens": 40, "total_tokens": 940}
    with pytest.raises(AnalystError, match="cut off") as caught:
        fake_openai(200, {**openai_body("{", "length"), "usage": tokens}).assess(item())
    assert caught.value.usage == {**USAGE, "served_model": "some-model"}


def test_only_named_providers_are_built(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert default_analysts() == {} and default_analysts([]) == {}
    assert list(default_analysts({"openai"})) == ["openai"]
    assert list(default_analysts(["openai", "claude"])) == ["claude", "openai"]
    with pytest.raises(ValueError, match="gemini"):
        default_analysts(["claude", "gemini"])


def test_openai_without_setup_says_what_is_missing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SPINDLESAGE_OPENAI_MODEL", raising=False)
    with pytest.raises(AnalystError, match="OPENAI_API_KEY and SPINDLESAGE_OPENAI_MODEL"):
        OpenAIAnalyst().assess(item())


# -- API ------------------------------------------------------------------------------


class FakeAnalyst:
    name, model = "claude", "fake-model"

    def __init__(self, error=None):
        self.error, self.items = error, []

    def assess(self, given):
        self.items.append(given)
        if self.error:
            raise AnalystError(self.error)
        return AnalystReply(parse_assessment(json.dumps(REPLY), given), USAGE)


KEYS = {"k-tech": ("alice", Role.TECHNICIAN), "k-view": ("vera", Role.VIEWER)}


@pytest.fixture(scope="module")
def services():
    return build_services(Settings(db_path=":memory:", ai4i_path=None, demo_scenario="healthy"))


@pytest.fixture
def api(services):
    analyst = FakeAnalyst()
    settings = Settings(db_path=":memory:", ai4i_path=None)
    keys = ApiKeyRegistry.from_plain_keys(KEYS)
    client = TestClient(create_app(settings, services, keys, analysts={"claude": analyst}))

    def post(body, key="k-tech", machine="cnc-sim-01"):
        return client.post(f"/machines/{machine}/acoustic", json=body, headers={"X-API-Key": key})

    return SimpleNamespace(client=client, post=post, analyst=analyst, store=services.store)


def test_measurements_only_calls_no_provider(api):
    reply = api.post({"recording": b64(wav(tone()))})
    assert reply.status_code == 200
    body = reply.json()
    assert body["assessment"] is None and body["model"] is None and body["error"] is None
    assert base64.b64decode(body["spectrogram"]).startswith(b"\x89PNG")
    assert api.analyst.items == []


def test_ai_result_is_audited_without_the_audio_and_opens_no_approval(api):
    clip = b64(wav(tone()))
    approvals = len(api.store.list_approvals())
    reply = api.post({"recording": clip, "reference": clip, "provider": "claude"})
    assert reply.json()["assessment"]["assessment"] == "possible_anomaly"
    assert api.analyst.items[0].reference is not None
    event = api.store.audit_events(limit=1000)[-1]
    assert event["action"] == "acoustic.analysed" and event["actor"] == "alice"
    assert event["details"]["had_reference"] is True
    assert clip[:200] not in json.dumps(event)
    assert api.store.verify_audit_chain().ok
    assert len(api.store.list_approvals()) == approvals


def test_a_provider_failure_still_returns_the_measurements(api):
    api.analyst.error = "Could not reach the Claude API"
    body = api.post({"recording": b64(wav(tone())), "provider": "claude"}).json()
    assert body["error"] == "Could not reach the Claude API"
    assert body["assessment"] is None and body["measurements"]["duration_s"] == 2.0


def test_two_full_length_clips_fit_the_body_limit(api):
    clip = b64(wav(tone(seconds=10)))
    assert len(json.dumps({"recording": clip, "reference": clip})) < MAX_BODY_BYTES
    assert api.post({"recording": clip, "reference": clip}).status_code == 200


def test_bad_requests_and_permissions(api):
    clip = b64(wav(tone()))
    assert api.post({"recording": "!!!"}).status_code == 422
    assert api.post({"recording": b64(b"nope")}).status_code == 422
    assert api.post({"recording": clip, "provider": "other"}).status_code == 422
    assert api.post({"recording": clip}, key="k-view").status_code == 403
    assert api.post({"recording": clip}, key="wrong").status_code == 401
    assert api.post({"recording": clip}, machine="nope").status_code == 404


def test_providers_list_never_shows_a_key(api, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.delenv("SPINDLESAGE_OPENAI_MODEL", raising=False)
    reply = api.client.get("/acoustic/providers", headers={"X-API-Key": "k-view"})
    assert "sk-secret" not in reply.text
    assert "SPINDLESAGE_OPENAI_MODEL" in reply.json()[1]["unavailable"]


def test_only_the_dashboard_may_use_the_microphone(services, tmp_path):
    (tmp_path / "index.html").write_text("<p>hi</p>", encoding="utf-8")
    app = create_app(Settings(db_path=":memory:", ai4i_path=None), services, dashboard_dir=tmp_path)
    client = TestClient(app)
    assert "microphone=(self)" in client.get("/dashboard/").headers["Permissions-Policy"]
    assert "microphone=()" in client.get("/health").headers["Permissions-Policy"]
