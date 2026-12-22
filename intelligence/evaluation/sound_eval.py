"""Experiment E: how well do the sound checks separate healthy from faulty clips?

Free baseline: each clip is measured with the same code as the live sound check, and scored by
its distance from the healthy reference clips. Nothing is sent anywhere.

AI mode sends each clip's measurements and spectrogram to a paid provider. It is a dry run by
default. A live run needs caps on requests and tokens, the provider named in
SPINDLESAGE_SOUND_PROVIDERS, and typed confirmation; it turns SDK retries off and stops before
any call whose worst case could pass a cap. Clips and labels belong to whoever supplies them;
results are not a validation of the sound check.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.metrics import roc_auc_score

from intelligence.acoustic.analysts import (
    OPENAI_MAX_OUTPUT_TOKENS,
    SYSTEM_PROMPT,
    TIMEOUT_S,
    AcousticAnalyst,
    AcousticInput,
    AnalystError,
    ClaudeAnalyst,
    OpenAIAnalyst,
)
from intelligence.acoustic.features import BANDS_HZ, measure, read_wav, spectrogram_png

PROVIDERS_VAR = "SPINDLESAGE_SOUND_PROVIDERS"
LABELS = ("normal", "anomaly")
FEATURES = ("level_dbfs", "crest_factor", "kurtosis", "spectral_centroid_hz")
BANDS = tuple(f"{low}-{high} Hz" for low, high in BANDS_HZ)
# The most output tokens each provider's analyst asks for. OpenAI's analyst sets no limit, so a
# call's cost cannot be bounded and live mode refuses it.
OUTPUT_LIMITS = {"claude": 16000, "openai": OPENAI_MAX_OUTPUT_TOKENS}
IMAGE_TOKENS = 1600  # above what one resized spectrogram costs
AI_SCORES = {"no_clear_anomaly": 0.0, "inconclusive": 0.5, "possible_anomaly": 1.0}


@dataclass(frozen=True)
class Clip:
    name: str
    label: str | None  # None for a healthy reference
    measurements: dict
    spectrogram: bytes


def load_manifest(path: Path) -> dict:
    """{"machine", "reference": [wav...], "clips": [{"audio", "label"}]}, paths relative to it."""
    path = Path(path)
    data = json.loads(path.read_text("utf-8"))
    if not data.get("reference") or not data.get("clips"):
        raise ValueError("the manifest needs at least one reference clip and one clip")
    for clip in data["clips"]:
        if clip["label"] not in LABELS:
            raise ValueError(f"label must be normal or anomaly, not {clip['label']!r}")
    return {
        "machine": str(data.get("machine", "machine")),
        "reference": [load_clip(path.parent / name, name, None) for name in data["reference"]],
        "clips": [
            load_clip(path.parent / c["audio"], c["audio"], c["label"]) for c in data["clips"]
        ],
    }


def load_clip(path: Path, name: str, label: str | None) -> Clip:
    recording = read_wav(Path(path).read_bytes())
    return Clip(name, label, measure(recording), spectrogram_png(recording))


def vector(measurements: dict) -> np.ndarray:
    bands = measurements["band_energy_percent"]
    return np.array([measurements[f] for f in FEATURES] + [bands.get(b, 0.0) for b in BANDS])


def baseline_scores(reference: list[Clip], clips: list[Clip]) -> list[float]:
    """Root-mean-square distance from the healthy references, in units of their spread.

    With few references the spread is floored at 5% of each value, so one clip is enough.
    """
    ref = np.stack([vector(c.measurements) for c in reference])
    centre = ref.mean(axis=0)
    spread = np.maximum(ref.std(axis=0), 0.05 * np.abs(centre) + 1e-6)
    return [
        round(float(np.sqrt(np.mean(((vector(c.measurements) - centre) / spread) ** 2))), 4)
        for c in clips
    ]


def auroc(labels: list[str], scores: list[float]) -> float | None:
    truth = [label == "anomaly" for label in labels]
    if len(set(truth)) < 2:
        return None
    return round(float(roc_auc_score(truth, scores)), 4)


def baseline(manifest: dict) -> dict:
    clips = manifest["clips"]
    scores = baseline_scores(manifest["reference"], clips)
    labels = [c.label for c in clips]
    return {
        "method": "distance from healthy references, existing measurements",
        "auroc": auroc(labels, scores),
        "counts": {
            "reference": len(manifest["reference"]),
            **{label: labels.count(label) for label in LABELS},
        },
        "clips": [
            {"name": c.name, "label": c.label, "score": s}
            for c, s in zip(clips, scores, strict=True)
        ],
    }


def ai_inputs(manifest: dict) -> list[tuple[Clip, AcousticInput]]:
    ref = manifest["reference"][0]
    return [
        (
            clip,
            AcousticInput(
                manifest["machine"],
                clip.measurements,
                clip.spectrogram,
                ref.measurements,
                ref.spectrogram,
            ),
        )
        for clip in manifest["clips"]
    ]


def worst_case_tokens(item: AcousticInput, output_limit: int) -> int:
    """An upper estimate for one call: a token per character, every image, the full reply."""
    text = len(SYSTEM_PROMPT) + len(item.prompt())
    return text + IMAGE_TOKENS * len(item.images()) + output_limit


def enabled_providers() -> set[str]:
    return {p.strip() for p in os.environ.get(PROVIDERS_VAR, "").lower().split(",") if p.strip()}


def live_refusal(providers: list[str], max_requests: int | None, max_tokens: int | None) -> str:
    """Why a live run may not start, or "" if it may."""
    if not max_requests or not max_tokens or max_requests < 1 or max_tokens < 1:
        return "--live needs --max-requests and --max-tokens, both positive"
    off = [p for p in providers if p not in enabled_providers()]
    if off:
        return f"{', '.join(off)} is off. Add it to {PROVIDERS_VAR} to allow paid calls"
    unbounded = [p for p in providers if p not in OUTPUT_LIMITS]
    if unbounded:
        return f"{', '.join(unbounded)} sets no reply limit, so its cost cannot be capped"
    return ""


def dry_run(manifest: dict, providers: list[str], max_requests, max_tokens) -> dict:
    items = ai_inputs(manifest)
    worst = {
        p: sum(worst_case_tokens(i, OUTPUT_LIMITS.get(p, 0)) for _, i in items)
        if p in OUTPUT_LIMITS
        else None
        for p in providers
    }
    return {
        "mode": "dry_run",
        "providers": providers,
        "providers_switched_on": sorted(set(providers) & enabled_providers()),
        "requests_per_provider": len(items),
        "requests_total": len(items) * len(providers),
        "max_requests": max_requests,
        "max_tokens": max_tokens,
        "worst_case_tokens": worst,
        "calls_made": 0,
    }


def build_live_analyst(name: str) -> AcousticAnalyst:
    """A real provider with SDK retries off, so one request is at most one billed call."""
    if name == "openai":
        import openai

        return OpenAIAnalyst(client=openai.OpenAI(timeout=TIMEOUT_S, max_retries=0))
    if name != "claude":
        raise ValueError(f"live mode does not support {name}")
    import anthropic

    return ClaudeAnalyst(client=anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0))


def run_live(
    items: list[tuple[Clip, AcousticInput]],
    analyst: AcousticAnalyst,
    max_requests: int,
    max_tokens: int,
    bound: Callable[[AcousticInput], int],
) -> dict:
    """Call the analyst once per clip, stopping before a call that could pass either cap."""
    calls: list[dict] = []
    used = 0
    stopped = None
    for clip, item in items:
        if len(calls) >= max_requests:
            stopped = "max_requests"
            break
        if used + bound(item) > max_tokens:
            stopped = "max_tokens"
            break
        record = {"name": clip.name, "label": clip.label}
        try:
            reply = analyst.assess(item)
            record["assessment"] = reply.assessment.assessment
            usage = reply.usage
        except AnalystError as exc:
            record["error"] = str(exc)
            usage = exc.usage
        record["usage"] = usage
        tokens = [(usage or {}).get(k) for k in ("input_tokens", "output_tokens")]
        # Not reported: assume the worst, so the cap still holds.
        used += sum(tokens) if usage and None not in tokens else bound(item)
        calls.append(record)
    answered = [c for c in calls if "assessment" in c]
    return {
        "mode": "live",
        "provider": analyst.name,
        "requested_model": analyst.model,
        "calls_made": len(calls),
        "tokens_counted": used,
        "stopped_by": stopped,
        "auroc": auroc(
            [c["label"] for c in answered], [AI_SCORES[c["assessment"]] for c in answered]
        ),
        "calls": calls,
    }


def render_summary_markdown(results: dict) -> str:
    b = results["baseline"]
    lines = [
        "# Experiment E: sound check evaluation",
        "",
        "Source: clips and labels supplied by the user; the user owns and is responsible for them.",
        "",
        "**A measurement on these clips only. The sound check is experimental and this is not a "
        "validation on real machines.**",
        "",
        f"Free baseline ({b['method']}): AUROC {b['auroc']}, counts {b['counts']}.",
        "",
    ]
    for ai in results.get("ai", []):
        if ai["mode"] == "dry_run":
            lines.append(
                f"AI dry run: {ai['requests_total']} requests to {', '.join(ai['providers'])} "
                f"needed for every clip; caps {ai['max_requests']} requests, "
                f"{ai['max_tokens']} tokens; worst-case tokens {ai['worst_case_tokens']}. "
                "No call was made."
            )
        else:
            lines.append(
                f"AI live ({ai['provider']}): {ai['calls_made']} calls, {ai['tokens_counted']} "
                f"tokens counted, stopped by {ai['stopped_by']}, AUROC {ai['auroc']}."
            )
    lines.append("")
    return "\n".join(lines)
