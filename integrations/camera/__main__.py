"""Watch a fixed camera for leaks (needs: uv sync --extra camera).

    uv run python -m integrations.camera --machine cnc-sim-01 --source simulated
    uv run python -m integrations.camera --machine cnc-sim-01 --source stream --region 0,0.5,1,0.5

Needs SPINDLESAGE_INGEST_KEY. For --source stream, set SPINDLESAGE_CAMERA_URL to the
camera's address, for example its RTSP address. It is read from the environment, not the
command line, because it usually contains a password. Start with the floor dry and clear.
"""

from __future__ import annotations

import argparse
import logging

from integrations.camera.sources import (
    LiveCamera,
    camera_url_from_env,
    load_cv2,
    simulated_leak,
    video_file,
)
from integrations.camera.watcher import WHOLE_PICTURE, LeakWatcher, parse_region
from integrations.sink import SinkError, ingest_key_from_env, urllib_post
from intelligence.vision.leak import LeakConfig


def _region(text: str):
    try:
        return parse_region(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SpindleSage camera leak watcher")
    parser.add_argument("--machine", required=True, help="machine the camera is watching")
    parser.add_argument(
        "--source", required=True, help="stream, webcam, simulated, or the path of a video file"
    )
    parser.add_argument("--region", type=_region, default=WHOLE_PICTURE)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--fps", type=float, default=2.0, help="pictures checked per second")
    parser.add_argument("--min-area", type=float, default=0.5, help="percent of the region")
    args = parser.parse_args(argv)
    if not 1 <= args.fps <= 10:
        parser.error("--fps must be between 1 and 10")
    if not 0.05 <= args.min_area <= 20:
        parser.error("--min-area must be between 0.05 and 20")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_cv2()
    post = urllib_post(args.api, ingest_key_from_env())
    if args.source == "stream":
        frames = LiveCamera(camera_url_from_env()).frames(args.fps)
    elif args.source == "webcam":
        frames = LiveCamera(0).frames(args.fps)
    elif args.source == "simulated":
        frames = simulated_leak(args.fps)
    else:
        frames = video_file(args.source, args.fps)
    watcher = LeakWatcher(
        args.machine,
        post,
        args.region,
        LeakConfig(min_area=args.min_area / 100),
        simulated=args.source == "simulated",
    )
    try:
        watcher.run(frames)
    except SinkError as exc:
        print(exc)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
