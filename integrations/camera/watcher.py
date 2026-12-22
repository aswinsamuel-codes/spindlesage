"""Connects the pictures, the leak detector and the API.

Video is processed here and never uploaded. Only a still picture of the watched area goes
to the API, and only with an alert. The watcher reads the camera; it cannot control it.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import UTC, datetime

import numpy as np

from integrations.camera.sources import Frame, load_cv2
from integrations.sink import PostFn, SinkError
from intelligence.vision.leak import LeakConfig, LeakDetector

log = logging.getLogger(__name__)

HEARTBEAT_S = 10.0
RETRY_S = 5.0
Region = tuple[float, float, float, float]
WHOLE_PICTURE: Region = (0.0, 0.0, 1.0, 1.0)


def parse_region(text: str) -> Region:
    """x,y,width,height as shares of the picture: 0,0.5,1,0.5 is the lower half."""
    try:
        x, y, w, h = (float(part) for part in text.split(","))
    except ValueError:
        raise ValueError("region must be four numbers: x,y,width,height") from None
    if not (x >= 0 and y >= 0 and w >= 0.05 and h >= 0.05 and x + w <= 1.0001 and y + h <= 1.0001):
        raise ValueError("region must fit inside the picture (0 to 1), at least 0.05 each way")
    return x, y, w, h


def region_box(frame: np.ndarray, region: Region) -> tuple[int, int, int, int]:
    """The region in pixels: left, top, right, bottom."""
    height, width = frame.shape[:2]
    x, y, w, h = region
    top, left = int(y * height), int(x * width)
    right, bottom = left + max(1, int(w * width)), top + max(1, int(h * height))
    return left, top, min(right, width), min(bottom, height)


def crop(frame: np.ndarray, region: Region) -> np.ndarray:
    left, top, right, bottom = region_box(frame, region)
    return frame[top:bottom, left:right]


def snapshot(picture: np.ndarray, max_width: int = 640) -> str:
    cv2 = load_cv2()
    if picture.shape[1] > max_width:
        size = (max_width, round(picture.shape[0] * max_width / picture.shape[1]))
        picture = cv2.resize(picture, size, interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise RuntimeError("could not encode the snapshot")
    return base64.standard_b64encode(data.tobytes()).decode("ascii")


class LeakWatcher:
    def __init__(
        self,
        machine_id: str,
        post: PostFn,
        region: Region = WHOLE_PICTURE,
        config: LeakConfig | None = None,
        simulated: bool = False,
        encode: Callable[[np.ndarray], str] = snapshot,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self.machine_id, self.region, self.simulated = machine_id, region, simulated
        self._post, self._encode, self._clock = post, encode, clock
        self._config = config
        self.detector = LeakDetector(config)
        self._shape: tuple[int, ...] | None = None
        self._learned: datetime | None = None  # when the current dry floor was learned
        self._unsent: dict | None = None
        self._last_heartbeat = self._last_attempt = float("-inf")
        self._state = ""

    def run(self, frames: Iterable[Frame]) -> None:
        now = 0.0
        for now, frame in frames:
            self.step(now, frame)
        if self._unsent:
            self._send_alert(now)

    def step(self, now: float, frame: np.ndarray | None) -> None:
        if frame is None:
            state = "no_video"
        elif self._shape not in (None, frame.shape):
            log.warning(
                "%s: the camera's picture size changed; learning the floor again, so check "
                "that it is dry",
                self.machine_id,
            )
            self.detector, self._shape = LeakDetector(self._config), frame.shape
            self._learned = None
            state = "view_blocked"
        else:
            self._shape = frame.shape
            picture = crop(frame, self.region)
            seen = self.detector.update(picture.mean(axis=2, dtype=np.float32), now)
            state = seen.state
            if state != "learning" and self._learned is None:
                self._learned = self._clock()
            if seen.alert:
                log.warning("%s: possible leak, %s", self.machine_id, seen.alert)
                self._unsent = {
                    **asdict(seen.alert),
                    "simulated": self.simulated,
                    "snapshot": self._encode(picture),
                }
                self._last_attempt = float("-inf")
        if self._unsent and now - self._last_attempt >= RETRY_S:
            self._send_alert(now)
        if state != self._state or now - self._last_heartbeat >= HEARTBEAT_S:
            if state != self._state:
                log.info("%s: %s", self.machine_id, state.replace("_", " "))
            self._state, self._last_heartbeat = state, now
            body = {"state": state, "simulated": self.simulated}
            if self._learned:  # an API that does not know this field ignores it
                body["learned_utc"] = self._learned.isoformat()
            self._try_post("camera", body)

    def _send_alert(self, now: float) -> None:
        self._last_attempt = now
        if self._try_post("leak-alerts", self._unsent):
            self._unsent = None

    def _try_post(self, path: str, body: dict) -> bool:
        """False if it should be tried again. A refused key or request stops the watcher."""
        try:
            status, payload = self._post(f"/machines/{self.machine_id}/{path}", body)
        except SinkError as exc:
            log.error("%s", exc)
            return False
        if status == 429 or status >= 500:
            log.error("The API answered HTTP %s; will retry", status)
            return False
        if status >= 400:
            detail = (payload or {}).get("detail")
            raise SinkError(f"The API refused the camera (HTTP {status}): {detail}", False)
        return True
