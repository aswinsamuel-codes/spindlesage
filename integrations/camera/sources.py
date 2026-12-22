"""Pictures for the watcher: a real camera, a video file, or a simulated leak."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections.abc import Iterator

import numpy as np

log = logging.getLogger(__name__)

URL_ENV = "SPINDLESAGE_CAMERA_URL"
STALE_S = 5.0
TIMEOUT_MS = 10_000

# (seconds, BGR picture) or (seconds, None) while there is no video
Frame = tuple[float, np.ndarray | None]


def _set_env(name: str, value: str) -> None:
    os.environ[name] = value
    if sys.platform == "win32":
        # OpenCV's FFmpeg library uses an older C runtime with its own copy of the
        # environment, so it does not see changes made through os.environ.
        ctypes.cdll.msvcrt._putenv(f"{name}={value}".encode())


def load_cv2():
    # FFmpeg would print the camera address, which usually contains its password.
    _set_env("OPENCV_FFMPEG_LOGLEVEL", "-8")
    _set_env("OPENCV_LOG_LEVEL", "SILENT")
    # Over UDP, lost packets smear the picture, which looks like a change on the floor.
    if "OPENCV_FFMPEG_CAPTURE_OPTIONS" not in os.environ:
        _set_env("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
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


def open_live(address: str | int):
    """Open a stream address or a webcam number. Check isOpened() on the result."""
    cv2 = load_cv2()
    if isinstance(address, int):
        return cv2.VideoCapture(address)
    limits = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, TIMEOUT_MS]
    limits += [cv2.CAP_PROP_READ_TIMEOUT_MSEC, TIMEOUT_MS]
    return cv2.VideoCapture(address, cv2.CAP_FFMPEG, limits)


def video_file(path: str, fps: float) -> Iterator[Frame]:
    """Play a recording as fast as possible, on the recording's own clock."""
    cv2 = load_cv2()
    capture = cv2.VideoCapture(path)
    if not capture.isOpened():
        raise SystemExit("Cannot open the video file given to --source")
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
        while not self._stop.is_set():
            capture = None
            try:
                capture = open_live(self._address)
                while capture.isOpened() and not self._stop.is_set():
                    ok, frame = capture.read()
                    if not ok or frame is None or not frame.size:
                        break
                    self._latest = (time.monotonic(), frame)
            except Exception as exc:  # anything else would end this thread and the video
                # Only the type: the text could contain the camera address.
                log.error("Reading the camera failed (%s); trying again", type(exc).__name__)
            finally:
                if capture is not None:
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
