"""Watch a fixed camera for leaks (needs: uv sync --extra camera).

    uv run python -m integrations.camera --machine cnc-sim-01 --source simulated
    uv run python -m integrations.camera --source stream --region 0,0.5,1,0.5 --check still.jpg
    uv run python -m integrations.camera --machine cnc-sim-01 --source stream --region 0,0.5,1,0.5

--check only tests the camera: it saves one picture with the region drawn on it and sends
nothing. Watching needs SPINDLESAGE_INGEST_KEY.

For --source stream, set SPINDLESAGE_CAMERA_URL to the camera's address, for example its RTSP
address. It is read from the environment, not the command line, because it usually contains a
password. Start with the floor dry and clear.
"""

from __future__ import annotations

import argparse
import logging
import sys

from integrations.camera.check import check_camera, still_path
from integrations.camera.sources import (
    URL_ENV,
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


def _refuse_addresses(argv: list[str]) -> None:
    """Before argparse, whose own errors would repeat an address and its password."""
    for index, arg in enumerate(argv):
        # "--a", "--ap" and "--api" are the only options that take an address.
        after_api = index > 0 and argv[index - 1] in ("--a", "--ap", "--api")
        if "://" in arg and not after_api and not arg.startswith(("--a=", "--ap=", "--api=")):
            raise SystemExit(
                "Do not put the camera address on the command line, because it usually contains "
                f"a password. Set {URL_ENV} to the address and use --source stream"
            )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    _refuse_addresses(argv)
    parser = argparse.ArgumentParser(description="SpindleSage camera leak watcher")
    parser.add_argument("--machine", help="machine the camera is watching")
    parser.add_argument(
        "--source", required=True, help="stream, webcam, simulated, or the path of a video file"
    )
    parser.add_argument("--region", type=_region, default=WHOLE_PICTURE)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--fps", type=float, default=2.0, help="pictures checked per second")
    parser.add_argument("--min-area", type=float, default=0.5, help="percent of the region")
    parser.add_argument(
        "--check",
        type=still_path,
        metavar="PICTURE",
        help="only test the camera: save one picture (.jpg or .png) showing the region, then exit",
    )
    args = parser.parse_args(argv)
    if not args.machine and not args.check:
        parser.error("--machine is required, except with --check")
    if not 1 <= args.fps <= 10:
        parser.error("--fps must be between 1 and 10")
    if not 0.05 <= args.min_area <= 20:
        parser.error("--min-area must be between 0.05 and 20")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_cv2()
    if args.check:
        return check_camera(args.source, args.region, args.check)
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
        simulated=args.source not in ("stream", "webcam"),  # a recording is not live either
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
