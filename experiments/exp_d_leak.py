"""Run Experiment D: replay labelled videos through the leak watcher. Free, sends nothing.

Examples:
    # Try it without footage, on the built-in simulated scenes
    uv run python -m experiments.exp_d_leak --simulated-demo

    # Your own recordings (needs: uv sync --extra camera); see exp_d_manifest.example.json
    uv run python -m experiments.exp_d_leak --manifest labels.json

Video paths in the manifest are relative to the manifest. Results are a measurement on that
footage, not a safety validation.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from intelligence.evaluation.leak_eval import (
    evaluate,
    load_manifest,
    render_summary_markdown,
    simulated_clips,
)
from intelligence.evaluation.provenance import write_run
from intelligence.vision.leak import LeakConfig

DEFAULT_OUTPUT = Path("experiments/results/exp_d")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Experiment D: leak detection replay")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="JSON list of labelled videos")
    source.add_argument(
        "--simulated-demo", action="store_true", help="use drawn scenes, no footage needed"
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--fps", type=float, default=2.0, help="pictures checked per second")
    parser.add_argument("--min-area", type=float, default=0.5, help="percent of the region")
    args = parser.parse_args(argv)
    if not 1 <= args.fps <= 10:
        parser.error("--fps must be between 1 and 10")
    if not 0.05 <= args.min_area <= 20:
        parser.error("--min-area must be between 0.05 and 20")

    config = LeakConfig(min_area=args.min_area / 100)
    if args.simulated_demo:
        clips, label = simulated_clips(args.fps), "simulated"
    else:
        from integrations.camera.sources import video_file

        try:
            entries = load_manifest(args.manifest)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            parser.error(f"cannot read the manifest: {exc}")
        clips = [
            (e["name"], video_file(str(e["video"]), args.fps), e["region"], e["events"])
            for e in entries
        ]
        label = "user_footage"
    results = evaluate(clips, config, args.fps, label)
    run_dir = write_run(results, args.output, "leak", render_summary_markdown(results))
    print(render_summary_markdown(results))
    print(f"Saved to {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
