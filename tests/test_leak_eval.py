"""Experiment D scoring and replay, on drawn scenes and made-up alert times only."""

import json

import pytest

from experiments import exp_d_leak
from intelligence.evaluation.leak_eval import (
    Event,
    load_manifest,
    score,
    simulated_clips,
    summarise,
    time_in_states,
)


def test_plan_case_miss_rate_delay_and_false_alerts_per_hour():
    events = [Event(100, 200, "leak"), Event(600, 700, "leak"), Event(900, 910, "distractor")]
    alerts = [(112.0, "emergency"), (150.0, "emergency"), (1500.0, "warning")]
    video = score(events, alerts, duration_s=1800)
    video["time_in_states_s"] = time_in_states([(0, "learning"), (10, "clear")], 1800)
    result = summarise([video])
    assert result["miss_rate"] == 0.5
    assert result["median_delay_s"] == 12
    assert result["false_alerts_per_hour"] == 2
    assert video["repeat_emergencies"] == 1
    assert result["not_watching_s"] == {"view_blocked": 0.0, "learning": 10.0}


def test_warning_and_late_emergency_are_false_and_counted_by_kind():
    events = [Event(10, 20, "leak"), Event(100, 110, "distractor")]
    alerts = [(15.0, "warning"), (51.0, "emergency"), (105.0, "emergency")]
    video = score(events, alerts, duration_s=3600)
    assert video["hits"] == 0
    assert len(video["false_alerts"]) == 3
    assert video["per_kind"]["distractor"]["false_alerts_during"] == 1
    assert video["per_kind"]["leak"]["false_alerts_during"] == 1


def test_manifest_paths_are_relative_to_the_manifest(tmp_path):
    entry = {"video": "a.mp4", "region": "0,0.5,1,0.5", "events": []}
    (tmp_path / "labels.json").write_text(json.dumps([entry]))
    [loaded] = load_manifest(tmp_path / "labels.json")
    assert loaded["video"] == tmp_path / "a.mp4"
    assert loaded["region"] == (0, 0.5, 1, 0.5)

    entry["video"] = "rtsp://user:pw@cam/stream"
    (tmp_path / "labels.json").write_text(json.dumps([entry]))
    with pytest.raises(ValueError, match="not stream addresses"):
        load_manifest(tmp_path / "labels.json")


def test_simulated_replay_hits_the_leak_and_ignores_the_walker():
    from intelligence.evaluation.leak_eval import evaluate
    from intelligence.vision.leak import LeakConfig

    result = evaluate(simulated_clips(2.0), LeakConfig(min_area=0.005), 2.0, "simulated")
    summary = result["summary"]
    assert summary["leaks"] == 1 and summary["miss_rate"] == 0
    assert summary["false_alerts"] == 0
    assert summary["not_watching_s"]["learning"] == 20.0


def test_cli_writes_json_and_an_honest_summary(tmp_path, capsys):
    assert exp_d_leak.main(["--simulated-demo", "--output", str(tmp_path)]) == 0
    [run] = tmp_path.iterdir()
    assert json.loads((run / "results.json").read_text())["source"] == "simulated"
    assert "not a safety validation" in (run / "summary.md").read_text()
