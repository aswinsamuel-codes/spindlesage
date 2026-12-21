"""Spot liquid spreading on a floor seen by a fixed camera.

Classical image processing, no trained model. The area is learned while it is dry. Later,
places that look different and stay different are measured:

* growing: the changed area keeps spreading in small steps, as a puddle does -> emergency.
* static:  it appeared at once and stays, like a dropped part -> warning to check.

People walking past do not stay, so they are ignored. This has been tested on simulated
scenes only. It cannot see clear liquid that leaves the floor looking the same, mist, gas,
or anything outside the picture, and it does not replace a certified leak detector.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal

import numpy as np

State = Literal["learning", "clear", "changed", "alert", "view_blocked"]
Severity = Literal["emergency", "warning"]


@dataclass(frozen=True)
class LeakConfig:
    learn_s: float = 10.0  # the watched area must be dry and empty for this long
    threshold: float = 12.0  # grey levels (0-255) that count as a change
    min_area: float = 0.005  # share of the watched area
    persist_s: float = 6.0  # a change must stay this long to count
    growth_window_s: float = 15.0
    min_growth_steps: int = 4  # separate seconds in the window in which the area grew
    static_s: float = 60.0
    blocked_area: float = 0.6
    adapt: float = 0.005  # how fast the dry picture follows slow light changes

    def __post_init__(self) -> None:
        if not 0 < self.min_area < self.blocked_area <= 1:
            raise ValueError("min_area must be positive and below blocked_area")


@dataclass(frozen=True)
class LeakAlert:
    severity: Severity
    area_percent: float
    seconds_visible: float


@dataclass(frozen=True)
class Observation:
    state: State
    area_percent: float
    alert: LeakAlert | None = None


def shrink(frame: np.ndarray, width: int = 160) -> np.ndarray:
    """Average blocks of a grey picture: smaller, and camera noise mostly cancels."""
    if frame.ndim != 2:
        raise ValueError("expected a greyscale picture")
    step = max(1, min(frame.shape[1] // width, frame.shape[0]))
    h, w = frame.shape[0] // step * step, frame.shape[1] // step * step
    blocks = frame[:h, :w].reshape(h // step, step, w // step, step)
    return blocks.mean(axis=(1, 3), dtype=np.float32)


class LeakDetector:
    """Feed it the watched area, about twice a second, with a steadily rising clock."""

    def __init__(self, config: LeakConfig | None = None):
        self.config = config or LeakConfig()
        self._learning: list[np.ndarray] = []
        self._start: float | None = None
        self._dry: np.ndarray | None = None
        self._changed_since: np.ndarray | None = None
        self._areas: deque[tuple[float, float]] = deque()
        self._first_seen: float | None = None
        self._alerted: Severity | None = None
        self._alerted_area = 0.0

    def update(self, frame: np.ndarray, now: float) -> Observation:
        small = shrink(frame)
        if self._dry is None:
            return self._learn(small, now)
        if small.shape != self._dry.shape:
            raise ValueError("the picture size changed; restart the watcher")

        config = self.config
        # Lights and camera exposure change the whole picture together; cancel that.
        gain = float(np.median((small + 1) / (self._dry + 1)))
        level = (small + 1) / max(gain, 1e-3) - 1
        changed = np.abs(level - self._dry) > config.threshold

        self._changed_since[changed & np.isnan(self._changed_since)] = now
        self._changed_since[~changed] = np.nan
        lasting = now - self._changed_since >= config.persist_s  # NaN compares as False
        area = float(lasting.mean())
        self._remember(area, now)

        quiet = ~changed
        self._dry[quiet] += config.adapt * (small[quiet] - self._dry[quiet])

        percent = round(100 * area, 2)
        alert = self._judge(area, now)
        if alert or self._alerted:
            return Observation("alert", percent, alert)
        if changed.mean() > config.blocked_area or not 0.2 < gain < 5:
            return Observation("view_blocked", percent)
        return Observation("changed" if area >= config.min_area else "clear", percent)

    def _learn(self, small: np.ndarray, now: float) -> Observation:
        self._start = now if self._start is None else self._start
        self._learning.append(small)
        if now - self._start < self.config.learn_s:
            return Observation("learning", 0.0)
        self._dry = np.median(np.stack(self._learning), axis=0)
        self._changed_since = np.full(self._dry.shape, np.nan)
        self._learning.clear()
        return Observation("clear", 0.0)

    def _remember(self, area: float, now: float) -> None:
        # One sample a second, so the camera's frame rate does not affect the growth check.
        if not self._areas or now - self._areas[-1][0] >= 1.0:
            self._areas.append((now, area))
        while now - self._areas[0][0] > self.config.growth_window_s and len(self._areas) > 1:
            self._areas.popleft()

        if area >= self.config.min_area:
            self._first_seen = now if self._first_seen is None else self._first_seen
        elif area < self.config.min_area / 2:
            self._first_seen = None  # cleaned up or gone, so the next leak alerts again
            self._alerted = None

    def _growing(self) -> bool:
        steps = np.diff([area for _, area in self._areas])
        rises = steps[steps > self.config.min_area / 50]
        if len(rises) < self.config.min_growth_steps:
            return False
        total = float(steps.sum())
        # A person or a box adds most of its area in one step. A puddle does not.
        return total >= self.config.min_area / 2 and float(rises.max()) <= 0.5 * total

    def _judge(self, area: float, now: float) -> LeakAlert | None:
        if self._first_seen is None or area < self.config.min_area:
            return None
        severity: Severity | None = None
        if self._growing():
            # Raise it again if it keeps spreading long after the first alert.
            if self._alerted != "emergency" or area >= 2 * self._alerted_area:
                severity = "emergency"
        elif self._alerted is None and now - self._first_seen >= self.config.static_s:
            severity = "warning"
        if severity is None:
            return None
        self._alerted, self._alerted_area = severity, area
        visible = now - self._first_seen + self.config.persist_s
        return LeakAlert(severity, round(100 * area, 2), round(visible, 1))
