"""Experiment D: replay labelled video through the leak watcher and score its alerts.

The video goes through the same LeakWatcher and LeakDetector as the live system, but the
watcher's API calls are caught here: nothing is sent and no ingest key is needed.

Scoring: an emergency from a leak's start to MATCH_AFTER_S after its end is a hit (the first
one; later emergencies for the same leak are repeats). Any other alert is false. The footage
belongs to whoever supplies it, and the result is a measurement on that footage, not a
safety validation.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from integrations.camera.sources import Frame
from integrations.camera.watcher import WHOLE_PICTURE, LeakWatcher, Region, parse_region
from intelligence.evaluation.provenance import environment, utc_now_iso
from intelligence.vision.leak import LeakConfig

MATCH_AFTER_S = 30.0
NOT_WATCHING = ("view_blocked", "learning")
KINDS = ("leak", "distractor")


@dataclass(frozen=True)
class Event:
    start_s: float
    end_s: float
    kind: str


@dataclass
class Replay:
    duration_s: float
    alerts: list[tuple[float, str]] = field(default_factory=list)  # (seconds, severity)
    states: list[tuple[float, str]] = field(default_factory=list)  # (seconds, new state)


def parse_events(raw: list[dict]) -> list[Event]:
    events = []
    for item in raw:
        event = Event(float(item["start_s"]), float(item["end_s"]), str(item["kind"]))
        if event.kind not in KINDS or not 0 <= event.start_s <= event.end_s:
            raise ValueError(f"bad event {item}: kind must be leak or distractor, start <= end")
        events.append(event)
    return events


def load_manifest(path: Path) -> list[dict]:
    """Entries with video (relative to the manifest), region and events."""
    entries = json.loads(Path(path).read_text("utf-8"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("the manifest must be a non-empty JSON list of entries")
    loaded = []
    for entry in entries:
        video = str(entry["video"])
        if "://" in video:
            raise ValueError("manifest videos must be files, not stream addresses")
        region = entry.get("region")
        loaded.append(
            {
                "video": Path(path).parent / video,
                "name": video,
                "region": parse_region(region) if region else WHOLE_PICTURE,
                "events": parse_events(entry.get("events", [])),
            }
        )
    return loaded


def replay(frames: Iterable[Frame], region: Region, config: LeakConfig, fps: float) -> Replay:
    """Run the live watcher on recorded frames, catching what it would send to the API."""
    clock = {"now": 0.0}
    result = Replay(0.0)

    def post(path: str, body: dict) -> tuple[int, dict]:
        if path.endswith("/leak-alerts"):
            result.alerts.append((clock["now"], body["severity"]))
        elif not result.states or result.states[-1][1] != body["state"]:
            result.states.append((clock["now"], body["state"]))
        return 201, {}

    watcher = LeakWatcher("replay", post, region, config, simulated=True, encode=lambda picture: "")
    last = None
    for now, frame in frames:
        clock["now"] = last = now
        watcher.step(now, frame)
    result.duration_s = 0.0 if last is None else last + 1.0 / fps
    return result


def time_in_states(states: list[tuple[float, str]], duration_s: float) -> dict[str, float]:
    totals: dict[str, float] = {}
    ends = [t for t, _ in states[1:]] + [duration_s]
    for (start, state), end in zip(states, ends, strict=True):
        totals[state] = totals.get(state, 0.0) + max(0.0, end - start)
    return totals


def score(events: list[Event], alerts: list[tuple[float, str]], duration_s: float) -> dict:
    """Match alerts to labelled events for one video."""
    leaks = [e for e in events if e.kind == "leak"]
    hit_at: dict[int, float] = {}
    false: list[dict] = []
    repeats = 0
    for t, severity in sorted(alerts):
        window = next(
            (
                i
                for i, e in enumerate(leaks)
                if severity == "emergency" and e.start_s <= t <= e.end_s + MATCH_AFTER_S
            ),
            None,
        )
        if window is None:
            during = next((e.kind for e in events if e.start_s <= t <= e.end_s), None)
            false.append({"t_s": t, "severity": severity, "during": during})
        elif window in hit_at:
            repeats += 1
        else:
            hit_at[window] = t
    delays = [hit_at[i] - leaks[i].start_s for i in sorted(hit_at)]
    per_kind = {
        kind: {
            "events": sum(e.kind == kind for e in events),
            "false_alerts_during": sum(f["during"] == kind for f in false),
        }
        for kind in KINDS
    }
    per_kind["leak"]["hits"] = len(hit_at)
    return {
        "duration_s": duration_s,
        "leaks": len(leaks),
        "hits": len(hit_at),
        "repeat_emergencies": repeats,
        "delays_s": delays,
        "false_alerts": false,
        "per_kind": per_kind,
    }


def summarise(videos: list[dict]) -> dict:
    """Pool the per-video scores into the reported numbers."""
    hours = sum(v["duration_s"] for v in videos) / 3600
    leaks = sum(v["leaks"] for v in videos)
    hits = sum(v["hits"] for v in videos)
    delays = [d for v in videos for d in v["delays_s"]]
    false = sum(len(v["false_alerts"]) for v in videos)
    blocked = {s: sum(v["time_in_states_s"].get(s, 0.0) for v in videos) for s in NOT_WATCHING}
    per_kind = {
        kind: {
            key: sum(v["per_kind"][kind].get(key, 0) for v in videos)
            for key in videos[0]["per_kind"][kind]
        }
        for kind in KINDS
    }
    return {
        "videos": len(videos),
        "hours": round(hours, 4),
        "leaks": leaks,
        "hits": hits,
        "miss_rate": None if not leaks else round(1 - hits / leaks, 4),
        "median_delay_s": None if not delays else round(float(np.median(delays)), 2),
        "false_alerts": false,
        "false_alerts_per_hour": None if not hours else round(false / hours, 3),
        "not_watching_s": {s: round(t, 1) for s, t in blocked.items()},
        "not_watching_percent": None
        if not hours
        else round(100 * sum(blocked.values()) / (hours * 3600), 2),
        "per_kind": per_kind,
    }


def evaluate(
    clips: list[tuple[str, Iterable[Frame], Region, list[Event]]],
    config: LeakConfig,
    fps: float,
    source: str,
) -> dict:
    videos = []
    for name, frames, region, events in clips:
        run = replay(frames, region, config, fps)
        result = score(events, run.alerts, run.duration_s)
        result["time_in_states_s"] = time_in_states(run.states, run.duration_s)
        videos.append({"name": name, **result, "alerts": run.alerts})
    return {
        "experiment": "exp_d_leak",
        "created_utc": utc_now_iso(),
        "source": source,
        "settings": {"fps": fps, "min_area": config.min_area, "match_after_s": MATCH_AFTER_S},
        "summary": summarise(videos),
        "videos": videos,
        "environment": environment(),
    }


def simulated_clips(fps: float) -> list[tuple[str, Iterable[Frame], Region, list[Event]]]:
    """Two drawn scenes from the built-in simulator, labelled by how they are drawn. NOT REAL.

    The walker crosses between 10.75 s and 15 s; the oil spreads from 15 s to the end.
    """
    from integrations.camera.sources import simulated_leak

    walker = Event(10.75, 15.0, "distractor")
    return [
        (
            "simulated-leak",
            simulated_leak(fps, leak_at_s=15.0, seconds=60.0, realtime=False),
            WHOLE_PICTURE,
            [walker, Event(15.0, 60.0, "leak")],
        ),
        (
            "simulated-walker-only",
            simulated_leak(fps, leak_at_s=1e9, seconds=60.0, realtime=False),
            WHOLE_PICTURE,
            [walker],
        ),
    ]


def render_summary_markdown(results: dict) -> str:
    s = results["summary"]
    simulated = results["source"] == "simulated"
    origin = (
        "Built-in simulated scenes (drawn, not real footage)."
        if simulated
        else "Footage and labels supplied by the user; the user owns and is responsible for them."
    )
    lines = [
        "# Experiment D: leak detection replay",
        "",
        f"Source: {origin}",
        "",
        "**This is a measurement on this footage only. It is not a safety validation, and the "
        "leak check is experimental and not a certified leak detector.**",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Videos | {s['videos']} ({s['hours']} h) |",
        f"| Leaks labelled / hit | {s['leaks']} / {s['hits']} |",
        f"| Miss rate | {s['miss_rate']} |",
        f"| Median delay (s) | {s['median_delay_s']} |",
        f"| False alerts | {s['false_alerts']} ({s['false_alerts_per_hour']} per hour) |",
        "| Not watching (s) | "
        + ", ".join(f"{state} {t}" for state, t in s["not_watching_s"].items())
        + f" ({s['not_watching_percent']}%) |",
        "",
        "| Event kind | Events | Hits | False alerts during |",
        "|---|---|---|---|",
    ]
    for kind, counts in s["per_kind"].items():
        lines.append(
            f"| {kind} | {counts['events']} | {counts.get('hits', '-')} | "
            f"{counts['false_alerts_during']} |"
        )
    lines += [
        "",
        f"A hit is the first emergency from a leak's start to {MATCH_AFTER_S:g} s after its end. "
        "Any other alert, warnings included, is false. Not watching is time in `view_blocked` "
        "or `learning`.",
        "",
    ]
    return "\n".join(lines)
