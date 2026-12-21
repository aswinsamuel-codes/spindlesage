"""Speed-drift check: does the spindle hold the speed it was told to hold?

A small deterministic rule that runs beside the anomaly detector. It compares
measured with commanded spindle speed:

    residual = (measured - commanded) / commanded

and raises an alarm when the residual is outside a direct limit for several
samples in a row, or when a two-sided CUSUM finds a small, lasting deviation.
The CUSUM is capped so that it clears soon after a drift ends, and each
sample's share is limited so that one bad reading cannot raise an alarm.
A drift that is already active stays active through a change of command for as
long as the speed is still outside the direct limit.

The limits are judgement, not calibrated values, and have only been tried on
simulated data. The check only reads telemetry.

It needs a commanded speed that already includes the operator's speed
override. Without that, a changed override looks like a fault, so the check
reports "not_assessed" instead of guessing.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

SpeedStatus = Literal["ok", "drift", "not_reached", "settling", "stopped", "not_assessed"]
SPEED_ALARMS: frozenset[str] = frozenset({"drift", "not_reached"})

DIRECT_LIMIT = 0.05
DIRECT_SAMPLES = 3
CUSUM_SLACK = 0.01  # k: deviation tolerated for ever
CUSUM_LIMIT = 0.05  # h
CUSUM_CAP = 0.06
SETTLE_SECONDS = 10.0


@dataclass(frozen=True)
class SpeedAssessment:
    status: SpeedStatus
    deviation_percent: float | None
    reason: str

    @property
    def alarm(self) -> bool:
        return self.status in SPEED_ALARMS

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "alarm": self.alarm,
            "deviation_percent": (
                None if self.deviation_percent is None else round(self.deviation_percent, 2)
            ),
            "reason": self.reason,
        }


def _walk(readings: pd.DataFrame) -> Iterator[tuple[SpeedStatus, float | None]]:
    """(status, residual) for each sample of one machine, oldest first."""
    seconds = (readings["timestamp"] - readings["timestamp"].iloc[0]).dt.total_seconds()
    previous: tuple[float, float] | None = None  # commanded speed, tool wear
    settle_from = high = low = 0.0
    reached = drifting = False
    outside = 0
    for commanded, measured, wear, now in zip(
        readings["commanded_speed_rpm"].astype("float64").tolist(),
        readings["rotational_speed_rpm"].tolist(),
        readings["tool_wear_min"].tolist(),
        seconds.tolist(),
        strict=True,
    ):
        if math.isnan(commanded):
            yield "not_assessed", None
            continue
        if previous is not None and wear < previous[1]:
            drifting = False  # a tool change is a fresh start
        if previous is None or commanded != previous[0] or wear < previous[1]:
            settle_from, high, low, outside = now, 0.0, 0.0, 0
            # When the command began before the first sample, nobody can say
            # it was never reached, so a deviation there counts as drift.
            reached = previous is None
        previous = (commanded, wear)
        if commanded == 0:
            drifting = False
            yield "stopped", None
            continue
        residual = (measured - commanded) / commanded
        drifting = drifting and abs(residual) > DIRECT_LIMIT
        waiting: SpeedStatus = "drift" if drifting else "settling"
        if now - settle_from < SETTLE_SECONDS:
            yield waiting, residual
            continue
        outside = outside + 1 if abs(residual) > DIRECT_LIMIT else 0
        if not reached:
            if outside:
                yield ("not_reached" if outside >= DIRECT_SAMPLES else waiting), residual
                continue
            reached = True
        share = max(-DIRECT_LIMIT, min(DIRECT_LIMIT, residual))
        high = min(CUSUM_CAP, max(0.0, high + share - CUSUM_SLACK))
        low = min(CUSUM_CAP, max(0.0, low - share - CUSUM_SLACK))
        drifting = outside >= DIRECT_SAMPLES or max(high, low) > CUSUM_LIMIT
        yield ("drift" if drifting else "ok"), residual


def speed_alarms(readings: pd.DataFrame) -> np.ndarray:
    """Alarm flag per row, for data whose command is known to include the override.

    Rows must be ordered by time within each machine.
    """
    alarm = np.zeros(len(readings), dtype=bool)
    for rows in readings.groupby("machine_id", sort=False).indices.values():
        alarm[rows] = [status in SPEED_ALARMS for status, _ in _walk(readings.iloc[rows])]
    return alarm


def assess_speed(frame: pd.DataFrame, command_includes_override: bool | None) -> SpeedAssessment:
    """Assess the latest sample of one machine, given its recent history."""
    ordered = frame.sort_values("timestamp")
    if "commanded_speed_rpm" not in ordered or pd.isna(ordered["commanded_speed_rpm"].iloc[-1]):
        return SpeedAssessment("not_assessed", None, "the latest reading has no commanded speed")
    if command_includes_override is None:
        return SpeedAssessment(
            "not_assessed",
            None,
            "the machine record does not say whether the commanded speed includes the "
            "operator's speed override",
        )
    if not command_includes_override:
        return SpeedAssessment(
            "not_assessed", None, "the commanded speed leaves out the operator's speed override"
        )

    status, residual = list(_walk(ordered))[-1]
    if residual is None:
        return SpeedAssessment(status, None, "the commanded speed is zero")
    percent = residual * 100.0
    commanded = ordered["commanded_speed_rpm"].iloc[-1]
    gap = (
        f"measured spindle speed is {abs(percent):.1f}% {'above' if percent > 0 else 'below'} "
        f"the commanded {commanded:.0f} rpm"
    )
    reason = {
        "ok": gap,
        "drift": f"{gap}, a lasting deviation",
        "not_reached": f"{gap} and has not reached it since the last speed or tool change",
        "settling": f"{gap}; the spindle is still settling after a speed or tool change",
    }[status]
    return SpeedAssessment(status, percent, reason)
