"""Run Experiment E: score labelled sound clips. The baseline is free and sends nothing.

Examples:
    # Free baseline only. clips.json:
    #   {"machine": "pump-01", "reference": ["ref1.wav"],
    #    "clips": [{"audio": "a.wav", "label": "normal"}, {"audio": "b.wav", "label": "anomaly"}]}
    uv run python -m experiments.exp_e_sound --manifest clips.json

    # Also show what an AI run would send and cost, without calling anything
    uv run python -m experiments.exp_e_sound --manifest clips.json --ai claude

    # PAID: needs claude in SPINDLESAGE_SOUND_PROVIDERS, both caps, and typed confirmation
    uv run python -m experiments.exp_e_sound --manifest clips.json --ai claude --live \\
        --max-requests 5 --max-tokens 120000

Clips must be 16-bit mono WAV, 1 to 10 s, 8 to 48 kHz, as the live sound check accepts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from intelligence.acoustic.analysts import PROVIDERS
from intelligence.acoustic.features import AudioError
from intelligence.evaluation import sound_eval
from intelligence.evaluation.provenance import environment, utc_now_iso, write_run

DEFAULT_OUTPUT = Path("experiments/results/exp_e")


def main(argv: list[str] | None = None, confirm=input) -> int:
    parser = argparse.ArgumentParser(description="Experiment E: sound check evaluation")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--ai", nargs="+", choices=PROVIDERS, default=[], metavar="PROVIDER")
    parser.add_argument("--live", action="store_true", help="make PAID calls to --ai providers")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--yes", action="store_true", help="skip the typed confirmation")
    args = parser.parse_args(argv)
    if args.live:
        if not args.ai:
            parser.error("--live needs --ai and a provider")
        reason = sound_eval.live_refusal(args.ai, args.max_requests, args.max_tokens)
        if reason:
            parser.error(reason)

    try:
        manifest = sound_eval.load_manifest(args.manifest)
    except (OSError, ValueError, KeyError, TypeError, AudioError) as exc:
        parser.error(f"cannot read the manifest: {exc}")
    results = {
        "experiment": "exp_e_sound",
        "created_utc": utc_now_iso(),
        "source": "user_clips",
        "baseline": sound_eval.baseline(manifest),
        "ai": [],
        "environment": environment(),
    }
    if args.ai and not args.live:
        plan = sound_eval.dry_run(manifest, args.ai, args.max_requests, args.max_tokens)
        results["ai"].append(plan)
        print(json.dumps(plan, indent=2))
    elif args.live:
        items = sound_eval.ai_inputs(manifest)
        print(
            f"PAID: up to {args.max_requests} calls in all to {', '.join(args.ai)}, "
            f"stopping before {args.max_tokens} tokens; {len(items)} clips."
        )
        if not args.yes and confirm("Type yes to make these paid calls: ").strip() != "yes":
            print("Cancelled; no call was made.")
            return 1
        for name in args.ai:  # the caps cover all providers together
            limit = sound_eval.OUTPUT_LIMITS[name]
            done = results["ai"]
            results["ai"].append(
                sound_eval.run_live(
                    items,
                    sound_eval.build_live_analyst(name),
                    args.max_requests - sum(r["calls_made"] for r in done),
                    args.max_tokens - sum(r["tokens_counted"] for r in done),
                    lambda item, limit=limit: sound_eval.worst_case_tokens(item, limit),
                )
            )
    summary = sound_eval.render_summary_markdown(results)
    run_dir = write_run(results, args.output, "sound", summary)
    print(summary)
    print(f"Saved to {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
