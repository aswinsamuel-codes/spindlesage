"""Try a camera before watching it: save one picture and say what the camera sends.

Nothing goes to the API, and no message contains the camera address.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import numpy as np

from integrations.camera.sources import (
    URL_ENV,
    camera_url_from_env,
    load_cv2,
    open_live,
    simulated_leak,
)
from integrations.camera.watcher import Region, region_box

WAIT_S = 15.0  # some cameras send a complete picture only every few seconds
LOOK_S = 3.0  # the first pictures of a stream are often incomplete

NO_STREAM = (
    f"Could not connect to the camera. Check the address in {URL_ENV}, the user name and "
    "password, and that this computer is on the camera's network. In the address, special "
    "characters in the password must be encoded, for example @ as %40 and # as %23."
)
NO_WEBCAM = (
    "Could not open the webcam. Check that it is plugged in and that no other program is using it."
)
NO_FILE = "Could not open the video file given to --source."
NO_PICTURE = (
    "Connected, but no picture arrived. Check that the camera shows video in its own app, or "
    "try its low-resolution sub-stream."
)


def still_path(text: str) -> Path:
    path = Path(text)
    if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        raise argparse.ArgumentTypeError("the picture's name must end in .jpg or .png")
    if not path.parent.is_dir():
        raise argparse.ArgumentTypeError("the folder for the picture does not exist")
    return path


def check_camera(source: str, region: Region, path: Path) -> int:
    if source == "simulated":
        fps = 2.0
        frame, rate = next(simulated_leak(fps, realtime=False))[1], fps
    else:
        if source == "stream":
            address, problem = camera_url_from_env(), NO_STREAM
        elif source == "webcam":
            address, problem = 0, NO_WEBCAM
        else:
            address, problem = source, NO_FILE
        try:
            # One try only: repeated wrong passwords can lock a camera account.
            frame, rate = _look(address, live=source in ("stream", "webcam"))
        except ConnectionError:
            print(problem)
            return 1
        if frame is None:
            print(NO_PICTURE)
            return 1

    if not _save(frame, region, path):
        print(f"The camera works, but the picture could not be saved to {path}")
        return 1
    height, width = frame.shape[:2]
    print("The camera works." if source in ("stream", "webcam") else "The source works.")
    print(f"Picture size: {width} x {height}")
    print(f"Frame rate: {rate:.3g} per second" if rate else "Frame rate: not known")
    print(f"Saved {path}. The box shows the watched region. Nothing was sent to the API.")
    return 0


def _look(address: str | int, live: bool) -> tuple[np.ndarray | None, float | None]:
    """The newest picture after a few seconds, and the frame rate."""
    cv2 = load_cv2()
    capture = None
    try:
        capture = open_live(address) if live else cv2.VideoCapture(address)
        if not capture.isOpened():
            raise ConnectionError
        rate = capture.get(cv2.CAP_PROP_FPS)
        newest, count, first = None, 0, 0.0
        until = time.monotonic() + WAIT_S
        while time.monotonic() < until:
            ok, frame = capture.read()
            if not ok or frame is None or not frame.size:
                if newest is not None or not live:
                    break
                time.sleep(0.1)  # one bad picture at the start is normal
                continue
            newest, count = frame, count + 1
            if count == 1:
                first = time.monotonic()
                until = first + LOOK_S
            if not live:
                break
        if not 1 <= rate <= 120:  # cameras often state nonsense, so count instead
            seconds = time.monotonic() - first
            rate = (count - 1) / seconds if count > 5 and seconds > 1 else None
        return newest, rate
    except cv2.error:  # its text could contain the address
        raise ConnectionError from None
    finally:
        if capture is not None:
            capture.release()


def _save(frame: np.ndarray, region: Region, path: Path) -> bool:
    cv2 = load_cv2()
    left, top, right, bottom = region_box(frame, region)
    line = max(2, frame.shape[1] // 300)
    picture = frame.copy()
    cv2.rectangle(picture, (left, top), (right - 1, bottom - 1), (0, 0, 255), line)
    ok, data = cv2.imencode(path.suffix.lower(), picture)
    if not ok:
        return False
    try:
        path.write_bytes(data.tobytes())  # cv2.imwrite cannot use some Windows paths
    except OSError:
        return False
    return True
