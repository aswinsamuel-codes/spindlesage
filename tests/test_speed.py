"""Speed-drift check (SYNTHETIC DATA; the limits are judgement, not calibrated)."""

import hashlib
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from core.telemetry.schema import SENSOR_FIELDS
from integrations.simulator.cnc import FaultEvent, SimulationConfig, simulate_cell
from intelligence.anomaly.monitor import AnomalyMonitor
from intelligence.anomaly.speed import assess_speed, speed_alarms

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def frame(commanded, measured, wear=None, step_s=30.0) -> pd.DataFrame:
    n = len(measured)
    return pd.DataFrame(
        {
            "timestamp": pd.date_range(T0, periods=n, freq=timedelta(seconds=step_s)),
            "machine_id": "m1",
            "commanded_speed_rpm": np.broadcast_to(np.asarray(commanded, dtype=float), n),
            "rotational_speed_rpm": np.asarray(measured, dtype=float),
            "tool_wear_min": np.arange(n) * step_s / 60.0 if wear is None else wear,
        }
    )


def statuses(readings: pd.DataFrame) -> list[str]:
    """The status after each sample, as a live caller would see it."""
    return [assess_speed(readings.iloc[: i + 1], True).status for i in range(len(readings))]


def test_slow_drift_is_found_before_five_percent():
    readings = frame(1500, 1500 - np.arange(75))  # ends just before -5 %
    result = statuses(readings)
    assert result[-1] == "drift"
    first = result.index("drift")
    assert -5.0 < assess_speed(readings.iloc[: first + 1], True).deviation_percent < -1.0
    assert set(result[1:first]) == {"ok"}


def test_drift_upwards_is_found_too():
    assert statuses(frame(1500, 1500 + np.arange(75)))[-1] == "drift"


def test_steady_speed_never_alarms():
    noise = np.random.default_rng(0).normal(0.0, 4.0, 2880)
    assert not speed_alarms(frame(1500, 1500 + noise)).any()


def test_command_change_reached_in_five_seconds():
    commanded = [1500] * 20 + [2000] * 40
    ramp = [1500, 1600, 1700, 1800, 1900]
    readings = frame(commanded, [1500] * 20 + ramp + [2000] * 35, step_s=1.0)
    assert not speed_alarms(readings).any()
    assert statuses(readings)[20:31] == ["settling"] * 10 + ["ok"]


def test_command_never_reached():
    result = statuses(frame([1500] * 10 + [2000] * 10, [1500] * 20))
    # One settling sample, then three in a row outside the limit.
    assert result[10:] == ["settling"] * 3 + ["not_reached"] * 7
    last = assess_speed(frame([1500] * 10 + [2000] * 10, [1500] * 20), True)
    assert last.alarm and last.to_dict()["deviation_percent"] == -25.0
    assert "has not reached" in last.reason


def test_deviation_from_before_the_window_is_drift():
    # The change of command is not in view, so "never reached" would be a guess.
    assert statuses(frame(2000, [1500] * 10))[-1] == "drift"


def test_alarm_clears_within_three_samples_after_a_drift():
    result = statuses(frame(1500, [1500] * 5 + [1275] * 40 + [1500] * 5))
    assert result[44] == "drift"
    assert result[47] == "ok"


@pytest.mark.parametrize("flag, words", [(None, "does not say"), (False, "leaves out")])
def test_not_assessed_unless_the_command_includes_the_override(flag, words):
    result = assess_speed(frame(1500, [1000] * 20), flag)
    assert result.to_dict() == {
        "status": "not_assessed", "alarm": False, "deviation_percent": None,
        "reason": result.reason,
    }  # fmt: skip
    assert words in result.reason


def test_not_assessed_without_a_command():
    readings = frame(1500, [1000] * 20)
    missing = readings.assign(commanded_speed_rpm=[1500.0] * 19 + [np.nan])
    for f in (missing, readings.drop(columns="commanded_speed_rpm")):
        assert assess_speed(f, True).status == "not_assessed"


def test_missing_commands_in_between_are_skipped():
    commanded = np.full(20, 1500.0)
    commanded[5:8] = np.nan
    assert not speed_alarms(frame(commanded, [1500] * 20)).any()
    assert statuses(frame(commanded, [1500] * 20))[-1] == "ok"


def test_command_zero_is_stopped():
    result = assess_speed(frame([1500] * 5 + [0] * 5, [1500] * 5 + [0] * 5), True)
    assert (result.status, result.alarm, result.deviation_percent) == ("stopped", False, None)


def test_tool_change_restarts_settling():
    wear = [200.0] * 10 + [0.0] * 10
    result = statuses(frame(1500, [1500] * 10 + [0] + [1500] * 9, wear))
    assert result[10:12] == ["settling", "ok"]
    assert "drift" not in result


def test_speed_alarms_keeps_machines_apart():
    a = frame(1500, [1200] * 10)
    b = frame(1500, [1500] * 10).assign(machine_id="m2")
    alarm = speed_alarms(pd.concat([a, b], ignore_index=True))
    assert alarm[:10].any() and not alarm[10:].any()


def test_simulator_sensors_are_unchanged_by_the_commanded_speed():
    # Pinned from v0.1 (commit 708761c), before commanded_speed_rpm existed.
    readings = simulate_cell(
        SimulationConfig(duration=timedelta(days=2), faults_per_machine=4, seed=3)
    ).readings
    values = np.round(readings[list(SENSOR_FIELDS)].to_numpy() * 1000).astype("<i8")
    assert hashlib.sha256(values.tobytes()).hexdigest() == (
        "2f2f81c59113ae6819eb370ca63272af6d70622492c11e157517006354f9e3d1"
    )
    healthy = readings[~readings["is_anomaly"]]
    gap = (healthy["rotational_speed_rpm"] - healthy["commanded_speed_rpm"]).abs()
    assert gap.max() < 30.0  # measured speed is the command plus noise (sd 4 rpm)


def test_monitor_alarm_is_detector_or_speed():
    def sim(hours, seed, faults=()):
        return simulate_cell(
            SimulationConfig(
                n_machines=1, duration=timedelta(hours=hours), seed=seed, scheduled_faults=faults
            )
        ).readings

    monitor = AnomalyMonitor().fit(sim(24, 1), sim(12, 2))
    fault = FaultEvent("cnc-sim-01", "speed_drift", T0, T0 + timedelta(minutes=90), 200.0)
    recent = sim(6, 3, (fault,)).head(100)
    seen = monitor.assess(recent, command_includes_override=True).to_dict()
    assert seen["speed"]["status"] == "drift"
    assert seen["alarm"] is True and seen["detector_alarm"] is False
    unseen = monitor.assess(recent).to_dict()
    assert unseen["speed"]["status"] == "not_assessed"
    assert unseen["alarm"] is False


def test_one_bad_reading_does_not_alarm():
    assert "drift" not in statuses(frame(1500, [1500] * 10 + [900] + [1500] * 10))


def test_active_drift_survives_a_change_of_command():
    commanded = [1500] * 20 + [1800] * 2
    result = statuses(frame(commanded, [1500] * 5 + [1300] * 15 + [1560] * 2))
    assert result[19:] == ["drift"] * 3


def test_drift_that_recovers_at_a_change_of_command_clears():
    commanded = [1500] * 20 + [1800] * 5
    result = statuses(frame(commanded, [1500] * 5 + [1300] * 15 + [1800] * 5))
    assert "drift" not in result[20:]
    assert result[-1] == "ok"
