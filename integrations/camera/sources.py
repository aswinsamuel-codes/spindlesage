"""Pictures for the watcher: a real camera, a video file, or a simulated leak."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator

import numpy as np

URL_ENV = "SPINDLESAGE_CAMERA_URL"
STALE_S = 5.0

# (seconds, BGR picture) or (seconds, None) while there is no video
Frame = tuple[float, np.ndarray | None]


def load_cv2():
    # FFmpeg would print the camera address, which usually contains its password.
    os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
    os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
    try:
        import cv2
    except ImportError:
        raise SystemExit("The camera watcher needs: uv sync --extra camera") from None
    return cv2


def camera_url_from_env() -> str:
    url = os.environ.get(URL_ENV)
    if not url:
        raise SystemExit(f"Set {URL_ENV} to the camera's stream, for example its RTSP address")
    return url


def video_file(path: str, fps: float) -> Iterator[Frame]:
    """Play a recording as fast as possible, on the recording's own clock."""
    cv2 = load_cv2()
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        raise SystemExit(f"Cannot open the video file {path}")
    try:
        rate = capture.get(cv2.CAP_PROP_FPS) or 25.0
        index, due = 0, 0.0
        while capture.grab():
            now = index / rate
            index += 1
            if now >= due:
                due = now + 1.0 / fps
                ok, frame = capture.retrieve()
                if ok:
                    yield now, frame
    finally:
        capture.release()


class LiveCamera:
    """Keeps only the newest picture and reconnects when the stream drops."""

    def __init__(self, address: str | int, retry_s: float = 5.0):
        self._address, self._retry_s = address, retry_s
        self._latest: tuple[float, np.ndarray] | None = None
        self._stop = threading.Event()

    def _read(self) -> None:
        cv2 = load_cv2()
        while not self._stop.is_set():
            capture = cv2.VideoCapture(self._address)
            while capture.isOpened() and not self._stop.is_set():
                ok, frame = capture.read()
                if not ok:
                    break
                self._latest = (time.monotonic(), frame)
            capture.release()
            self._stop.wait(self._retry_s)

    def frames(self, fps: float) -> Iterator[Frame]:
        threading.Thread(target=self._read, daemon=True).start()
        started = time.monotonic()
        try:
            while True:
                now, latest = time.monotonic(), self._latest
                if latest and now - latest[0] < STALE_S:
                    yield now, latest[1]
                elif now - started > STALE_S:
                    yield now, None
                time.sleep(1.0 / fps)
        finally:
            self._stop.set()


def simulated_leak(
    fps: float, leak_at_s: float = 15.0, seconds: float = 60.0, realtime: bool = True
) -> Iterator[Frame]:
    """A drawn floor: a person walks past, then oil spreads from the machine. NOT REAL."""
    rng = np.random.default_rng(0)
    height, width = 360, 640
    y, x = np.mgrid[0:height, 0:width]
    floor = 150 + 12 * np.sin(x / 90) + 8 * np.cos(y / 70)
    floor[(x % 128 < 2) | (y % 120 < 2)] -= 25
    floor[:110, 180:460] = 70  # the machine
    for index in range(int(seconds * fps)):
        now = index / fps
        grey = floor.copy()
        spread = max(0.0, now - leak_at_s)
        if spread:
            radius = 14 * np.sqrt(spread)
            angle = np.arctan2(y - 150, x - 320)
            edge = radius * (1 + 0.15 * np.sin(3 * angle) + 0.08 * np.cos(5 * angle))
            grey[np.hypot((x - 320) / 1.6, y - 150) < edge] -= 55
        walker = int(width * (now - 11) / 4)
        if -40 < walker < width:
            grey[200:340, max(0, walker) : walker + 40] = 40
        grey = np.clip(grey + rng.normal(0, 3, grey.shape), 0, 255)
        yield now, np.repeat(grey[..., None], 3, axis=2).astype(np.uint8)
        if realtime:
            time.sleep(1.0 / fps)
