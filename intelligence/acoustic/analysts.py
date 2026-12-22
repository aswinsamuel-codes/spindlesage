"""AI providers that interpret a recording's measurements and spectrogram.

* claude: the Claude API through the official SDK.
* openai: OpenAI, or any server with an OpenAI-compatible Chat Completions API that
  accepts images and JSON schemas (set OPENAI_BASE_URL). Needs the "openai" extra.

General-purpose models are not validated for diagnosing machine sounds, so the result
is a lead for a person to check. It never opens an action or reaches a machine.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from intelligence.agent.engines import DEFAULT_MODEL, FALLBACK_BETA

PROVIDERS = ("claude", "openai")
OPENAI_MODEL_VAR = "SPINDLESAGE_OPENAI_MODEL"
TIMEOUT_S = 120.0

SYSTEM_PROMPT = """\
You help a maintenance technician interpret a short sound recording of a machine. You cannot \
hear it. You receive measurements computed from the recording and a spectrogram: time runs left \
to right, frequency rises from 0 Hz at the bottom to half the sample rate at the top, and \
brighter means louder. There may also be a reference recorded while the machine was healthy.

How to work:
- Base every observation on the measurements, and list the exact names of the measurements that \
support it, for example "crest_factor" or "strongest_tones". Prefix reference measurements with \
"reference.".
- With a reference, describe what changed. Without one you do not know how this machine normally \
sounds, so use "possible_anomaly" only for clear signs such as repeated impacts, and never use \
high confidence.
- "possible_anomaly" needs at least one observation.
- Use "inconclusive" when the recording is quiet, clipped, short or ambiguous.
- Offer causes as possibilities to check, never as a diagnosis. Do not predict when a part will \
fail.
- Microphone position, room noise and other machines change the sound. Say so where it matters.
- Suggest checks a technician can do. Include lockout before any physical inspection. You never \
control machines.
- Write short, plain sentences.
"""


class AnalystError(RuntimeError):
    """The provider gave no usable result; the message is safe to show to the user.

    `usage` is set when the provider answered, because such a call is billed.
    """

    def __init__(self, message: str, usage: dict | None = None):
        super().__init__(message)
        self.usage = usage


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statement: str = Field(min_length=1)
    measurements: list[str] = Field(min_length=1)


class Assessment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assessment: Literal["no_clear_anomaly", "possible_anomaly", "inconclusive"]
    confidence: Literal["low", "medium", "high"]
    summary: str = Field(min_length=1)
    observations: list[Observation]
    possible_causes: list[str]
    suggested_checks: list[str]
    limitations: list[str]


def _strings() -> dict:
    return {"type": "array", "items": {"type": "string"}}


ASSESSMENT_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "assessment": {
            "type": "string",
            "enum": ["no_clear_anomaly", "possible_anomaly", "inconclusive"],
        },
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "summary": {"type": "string"},
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"statement": {"type": "string"}, "measurements": _strings()},
                "required": ["statement", "measurements"],
                "additionalProperties": False,
            },
        },
        "possible_causes": _strings(),
        "suggested_checks": _strings(),
        "limitations": _strings(),
    },
    "required": [
        "assessment",
        "confidence",
        "summary",
        "observations",
        "possible_causes",
        "suggested_checks",
        "limitations",
    ],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class AcousticInput:
    machine: str
    measurements: dict
    spectrogram: bytes
    reference: dict | None = None
    reference_spectrogram: bytes | None = field(default=None, repr=False)

    def prompt(self) -> str:
        data = {"machine": self.machine, "measurements": self.measurements}
        if self.reference is not None:
            data["reference"] = self.reference
        images = "The first image is the recording"
        images += "; the second is the healthy reference." if self.reference else "."
        return f"{images}\n\n{json.dumps(data, indent=2)}\n\nAssess this recording."

    def images(self) -> list[str]:
        pictures = [self.spectrogram, self.reference_spectrogram]
        return [base64.standard_b64encode(p).decode("ascii") for p in pictures if p]


@dataclass(frozen=True)
class AnalystReply:
    assessment: Assessment
    usage: dict | None  # served_model, input_tokens, output_tokens


class AcousticAnalyst(Protocol):
    name: str
    model: str

    def assess(self, item: AcousticInput) -> AnalystReply: ...


def parse_assessment(text: str | None, item: AcousticInput) -> Assessment:
    """Validate the reply and reject observations that cite measurements we did not take."""
    try:
        result = Assessment.model_validate(json.loads(text or ""))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AnalystError("The AI reply did not match the expected format") from exc
    known = set(item.measurements) | {f"reference.{k}" for k in item.reference or {}}
    cited = [m for o in result.observations for m in o.measurements]
    # "band_energy_percent.0-250 Hz" counts as a citation of "band_energy_percent".
    if any(not any(m == k or m.startswith((f"{k}.", f"{k}[")) for k in known) for m in cited):
        raise AnalystError("The AI cited measurements that do not exist, so its reply was rejected")
    if result.assessment == "possible_anomaly" and not result.observations:
        raise AnalystError("The AI reported an anomaly without evidence, so it was rejected")
    if item.reference is None and result.confidence == "high":
        result = result.model_copy(update={"confidence": "medium"})
    return result


def _usage(response, input_name: str, output_name: str) -> dict:
    """What was billed, and the model that answered: a fallback may have. None = not reported."""
    tokens = getattr(response, "usage", None)
    return {
        "served_model": getattr(response, "model", None),
        "input_tokens": getattr(tokens, input_name, None),
        "output_tokens": getattr(tokens, output_name, None),
    }


def _reply(text: str | None, item: AcousticInput, usage: dict | None) -> AnalystReply:
    try:
        return AnalystReply(parse_assessment(text, item), usage)
    except AnalystError as exc:
        exc.usage = usage
        raise


class ClaudeAnalyst:
    name = "claude"

    def __init__(self, client=None, model: str = DEFAULT_MODEL):
        self._client = client
        self.model = model

    def assess(self, item: AcousticInput) -> AnalystReply:
        import anthropic

        content: list[dict] = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": data},
            }
            for data in item.images()
        ]
        content.append({"type": "text", "text": item.prompt()})
        try:
            client = self._client or anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=1)
            response = client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": "medium",
                    "format": {"type": "json_schema", "schema": ASSESSMENT_JSON_SCHEMA},
                },
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.AuthenticationError as exc:
            raise AnalystError("Claude rejected the credentials on the server") from exc
        except anthropic.RateLimitError as exc:
            raise AnalystError("Claude's rate limit was reached; try again later") from exc
        except anthropic.APIStatusError as exc:
            raise AnalystError(f"The Claude API returned error {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise AnalystError("Could not reach the Claude API") from exc
        except (anthropic.AnthropicError, TypeError) as exc:
            # The SDK raises before sending anything when it finds no credentials.
            raise AnalystError("Claude is not set up on the server; see the docs") from exc
        usage = _usage(response, "input_tokens", "output_tokens")
        if response.stop_reason == "refusal":
            raise AnalystError("Claude declined this request", usage)
        if response.stop_reason == "max_tokens":
            raise AnalystError("Claude's reply was cut off", usage)
        text = next((b.text for b in response.content if b.type == "text"), None)
        return _reply(text, item, usage)


# Room for a reasoning model's hidden reasoning as well as the short JSON reply.
OPENAI_MAX_OUTPUT_TOKENS = 16000


class OpenAIAnalyst:
    name = "openai"

    def __init__(self, client=None, model: str | None = None):
        self._client = client
        self.model = model or os.environ.get(OPENAI_MODEL_VAR, "")

    def assess(self, item: AcousticInput) -> AnalystReply:
        reason = None if self._client else openai_unavailable()
        if reason:
            raise AnalystError(reason)
        import openai

        content: list[dict] = [{"type": "text", "text": item.prompt()}]
        content += [
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}
            for data in item.images()
        ]
        try:
            client = self._client or openai.OpenAI(timeout=TIMEOUT_S, max_retries=1)
            response = client.chat.completions.create(
                model=self.model,
                max_completion_tokens=OPENAI_MAX_OUTPUT_TOKENS,  # caps the cost of one call
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": content},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "acoustic_assessment",
                        "strict": True,
                        "schema": ASSESSMENT_JSON_SCHEMA,
                    },
                },
            )
        except openai.AuthenticationError as exc:
            raise AnalystError("OpenAI rejected the credentials on the server") from exc
        except openai.RateLimitError as exc:
            raise AnalystError("OpenAI's rate limit or quota was reached") from exc
        except openai.APIStatusError as exc:
            raise AnalystError(f"The OpenAI API returned error {exc.status_code}") from exc
        except openai.APIConnectionError as exc:
            raise AnalystError("Could not reach the OpenAI-compatible server") from exc
        except openai.OpenAIError as exc:
            raise AnalystError("OpenAI is not set up on the server; see the docs") from exc
        usage = _usage(response, "prompt_tokens", "completion_tokens")
        if not response.choices:
            raise AnalystError("The OpenAI reply was empty", usage)
        choice = response.choices[0]
        if getattr(choice.message, "refusal", None):
            raise AnalystError("The OpenAI model declined this request", usage)
        if choice.finish_reason == "length":
            raise AnalystError("The OpenAI reply was cut off", usage)
        return _reply(choice.message.content, item, usage)


def openai_unavailable() -> str | None:
    """Why the OpenAI provider cannot run, or None. Never includes the key."""
    if importlib.util.find_spec("openai") is None:
        return "Install it on the server with: uv sync --extra openai"
    missing = [v for v in ("OPENAI_API_KEY", OPENAI_MODEL_VAR) if not os.environ.get(v)]
    return f"Set {' and '.join(missing)} on the server" if missing else None


def default_analysts(enabled: Collection[str] = ()) -> dict[str, AcousticAnalyst]:
    """Only the providers the owner named. Calls can cost money, so the default is none."""
    unknown = sorted(set(enabled) - set(PROVIDERS))
    if unknown:
        raise ValueError(f"Unknown sound provider: {', '.join(unknown)}")
    builders = {"claude": ClaudeAnalyst, "openai": OpenAIAnalyst}
    return {name: builders[name]() for name in PROVIDERS if name in enabled}
