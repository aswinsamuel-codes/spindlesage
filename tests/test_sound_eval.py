"""Experiment E on synthetic WAV clips, with fake analysts only: no call leaves the test."""

import json
import wave

import numpy as np
import pytest

from experiments import exp_e_sound
from intelligence.acoustic.analysts import AnalystReply, Assessment
from intelligence.evaluation import sound_eval

RATE = 16000


def _wav(path, knocks: bool, seed: int) -> None:
    t = np.arange(2 * RATE) / RATE
    x = 0.2 * np.sin(2 * np.pi * 120 * t) + 0.02 * np.random.default_rng(seed).normal(size=t.size)
    if knocks:
        x[::1600] += 0.8
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


@pytest.fixture
def manifest_path(tmp_path):
    _wav(tmp_path / "ref.wav", False, 0)
    clips = []
    for i in range(5):
        _wav(tmp_path / f"n{i}.wav", False, 10 + i)
        _wav(tmp_path / f"a{i}.wav", True, 20 + i)
        clips += [
            {"audio": f"n{i}.wav", "label": "normal"},
            {"audio": f"a{i}.wav", "label": "anomaly"},
        ]
    path = tmp_path / "clips.json"
    path.write_text(json.dumps({"machine": "m1", "reference": ["ref.wav"], "clips": clips}))
    return path


class FakeAnalyst:
    name, model = "fake", "fake-model"

    def __init__(self):
        self.calls = 0

    def assess(self, item):
        self.calls += 1
        result = Assessment(
            assessment="no_clear_anomaly",
            confidence="low",
            summary="fake",
            observations=[],
            possible_causes=[],
            suggested_checks=[],
            limitations=[],
        )
        return AnalystReply(
            result, {"served_model": "fake-1", "input_tokens": 10, "output_tokens": 5}
        )


def test_baseline_separates_knocking_clips(manifest_path):
    result = sound_eval.baseline(sound_eval.load_manifest(manifest_path))
    assert result["auroc"] == 1.0
    assert result["counts"] == {"reference": 1, "normal": 5, "anomaly": 5}


def test_cap_of_three_makes_exactly_three_calls(manifest_path):
    items = sound_eval.ai_inputs(sound_eval.load_manifest(manifest_path))
    analyst = FakeAnalyst()
    result = sound_eval.run_live(items, analyst, 3, 10**6, lambda item: 100)
    assert analyst.calls == 3 == result["calls_made"]
    assert result["stopped_by"] == "max_requests"
    assert result["calls"][0]["usage"]["served_model"] == "fake-1"


def test_token_cap_stops_before_a_call_that_could_pass_it(manifest_path):
    items = sound_eval.ai_inputs(sound_eval.load_manifest(manifest_path))
    analyst = FakeAnalyst()
    # Each call counts 15 tokens and may need 100: 0+100 and 15+100 fit in 129, 30+100 does not.
    result = sound_eval.run_live(items, analyst, 10, 129, lambda item: 100)
    assert analyst.calls == 2 and result["stopped_by"] == "max_tokens"


def test_dry_run_makes_no_call(manifest_path, monkeypatch, capsys):
    fake = FakeAnalyst()
    monkeypatch.setattr(sound_eval, "build_live_analyst", lambda name: fake)
    argv = ["--manifest", str(manifest_path), "--output", str(manifest_path.parent / "out")]
    assert exp_e_sound.main([*argv, "--ai", "claude", "--max-requests", "3"]) == 0
    assert fake.calls == 0
    assert '"requests_total": 10' in capsys.readouterr().out


@pytest.mark.parametrize(
    ("env", "extra"),
    [
        ("", ["--max-requests", "3", "--max-tokens", "100000"]),  # provider not switched on
        ("openai", ["--max-requests", "3", "--max-tokens", "100000"]),  # another provider
        ("claude", ["--max-requests", "3"]),  # no token cap
    ],
)
def test_live_is_refused_without_setting_or_caps(manifest_path, monkeypatch, env, extra):
    fake = FakeAnalyst()
    monkeypatch.setattr(sound_eval, "build_live_analyst", lambda name: fake)
    monkeypatch.setenv(sound_eval.PROVIDERS_VAR, env)
    argv = ["--manifest", str(manifest_path), "--output", str(manifest_path.parent / "out")]
    with pytest.raises(SystemExit) as exit_info:
        exp_e_sound.main([*argv, "--ai", "claude", "--live", "--yes", *extra])
    assert exit_info.value.code == 2
    assert fake.calls == 0


def test_live_needs_typed_confirmation(manifest_path, monkeypatch):
    fake = FakeAnalyst()
    monkeypatch.setattr(sound_eval, "build_live_analyst", lambda name: fake)
    monkeypatch.setenv(sound_eval.PROVIDERS_VAR, "claude")
    argv = ["--manifest", str(manifest_path), "--output", str(manifest_path.parent / "out")]
    argv += ["--ai", "claude", "--live", "--max-requests", "3", "--max-tokens", "100000"]
    assert exp_e_sound.main(argv, confirm=lambda prompt: "no") == 1
    assert fake.calls == 0
    assert exp_e_sound.main(argv, confirm=lambda prompt: "yes") == 0
    assert fake.calls == 3


def test_openai_has_a_reply_limit_so_live_may_use_it(monkeypatch):
    # OpenAI replies are capped since v0.2, so its worst case can be counted.
    monkeypatch.setenv(sound_eval.PROVIDERS_VAR, "openai")
    assert sound_eval.live_refusal(["openai"], 3, 100000) == ""
    assert sound_eval.OUTPUT_LIMITS["openai"] == 16000


def test_unknown_provider_cannot_be_capped(monkeypatch):
    monkeypatch.setenv(sound_eval.PROVIDERS_VAR, "other")
    assert "cannot be capped" in sound_eval.live_refusal(["other"], 3, 100000)
