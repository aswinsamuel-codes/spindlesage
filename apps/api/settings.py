"""API settings from environment variables (all optional).

SPINDLESAGE_DATA_DIR          default .spindlesage (git-ignored)
SPINDLESAGE_DB_PATH           default <data dir>/spindlesage.db
SPINDLESAGE_API_KEYS_FILE     default <data dir>/api_keys.json
SPINDLESAGE_ENGINE            rules (default) or claude
SPINDLESAGE_DEMO_SCENARIO     preload simulated telemetry: healthy, spindle_overheat, ...
SPINDLESAGE_APPROVAL_TTL_HOURS  default 8
SPINDLESAGE_AI4I_PATH         default datasets/raw/ai4i2020/ai4i2020.csv
SPINDLESAGE_EXPOSE_DOCS       1 (default) or 0 to hide /docs and /openapi.json
SPINDLESAGE_SOUND_PROVIDERS   comma list of claude, openai; default none, because calls cost money
SPINDLESAGE_SOUND_AI_PER_HOUR   AI sound calls for the whole server, default 20
SPINDLESAGE_SNAPSHOT_DAYS     delete leak pictures this long after acknowledgement, default 30;
                              0 keeps them
SPINDLESAGE_TELEGRAM_BOT_TOKEN  phone alerts, default off. A secret. Needs the chat ID too
SPINDLESAGE_TELEGRAM_CHAT_ID  number of the chat that receives them
SPINDLESAGE_ALERT_REPEAT_MIN  minutes between leak emergency reminders, 1 to 60, default 5
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from core.ingestion.ai4i import DEFAULT_PATH as AI4I_DEFAULT


def _whole_number(name: str, default: int) -> int:
    text = os.environ.get(name, "").strip()
    try:
        return int(text) if text else default
    except ValueError:
        raise ValueError(f"{name} must be a whole number") from None


@dataclass(frozen=True)
class Settings:
    db_path: Path | str = Path(".spindlesage/spindlesage.db")
    api_keys_file: Path = Path(".spindlesage/api_keys.json")
    engine: str = "rules"
    demo_scenario: str | None = None
    approval_ttl_hours: float = 8.0
    ai4i_path: Path | None = AI4I_DEFAULT
    seed: int = 0
    # Interactive API docs at /docs. Set SPINDLESAGE_EXPOSE_DOCS=0 to hide them.
    expose_docs: bool = True
    sound_providers: tuple[str, ...] = ()
    sound_ai_per_hour: int = 20
    snapshot_days: int = 30
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = field(default=None, repr=False)
    alert_repeat_min: int = 5

    def __post_init__(self) -> None:
        if self.engine not in ("rules", "claude"):
            raise ValueError("engine must be 'rules' or 'claude'")
        if self.approval_ttl_hours <= 0:
            raise ValueError("approval_ttl_hours must be positive")
        if self.sound_ai_per_hour < 0:
            raise ValueError("SPINDLESAGE_SOUND_AI_PER_HOUR must not be negative")
        if not 0 <= self.snapshot_days <= 36_500:
            raise ValueError("SPINDLESAGE_SNAPSHOT_DAYS must be 0 (keep) or a number of days")
        if not 1 <= self.alert_repeat_min <= 60:
            raise ValueError("SPINDLESAGE_ALERT_REPEAT_MIN must be between 1 and 60")
        # These messages never contain the values.
        if self.telegram_bot_token and not self.telegram_chat_id:
            raise ValueError("SPINDLESAGE_TELEGRAM_CHAT_ID is missing; phone alerts need both")
        if self.telegram_chat_id and not self.telegram_bot_token:
            raise ValueError("SPINDLESAGE_TELEGRAM_BOT_TOKEN is missing; phone alerts need both")
        if self.telegram_bot_token:
            if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self.telegram_bot_token):
                raise ValueError("SPINDLESAGE_TELEGRAM_BOT_TOKEN is not a bot token")
            # Not a @name: those are public channels.
            if not re.fullmatch(r"-?[0-9]+", self.telegram_chat_id):
                raise ValueError("SPINDLESAGE_TELEGRAM_CHAT_ID must be a number")

    @classmethod
    def from_env(cls) -> Settings:
        data_dir = Path(os.environ.get("SPINDLESAGE_DATA_DIR", ".spindlesage"))
        ai4i = os.environ.get("SPINDLESAGE_AI4I_PATH")
        providers = os.environ.get("SPINDLESAGE_SOUND_PROVIDERS", "").lower().split(",")
        return cls(
            db_path=Path(os.environ.get("SPINDLESAGE_DB_PATH", data_dir / "spindlesage.db")),
            api_keys_file=Path(
                os.environ.get("SPINDLESAGE_API_KEYS_FILE", data_dir / "api_keys.json")
            ),
            engine=os.environ.get("SPINDLESAGE_ENGINE", "rules"),
            demo_scenario=os.environ.get("SPINDLESAGE_DEMO_SCENARIO") or None,
            approval_ttl_hours=float(os.environ.get("SPINDLESAGE_APPROVAL_TTL_HOURS", "8")),
            ai4i_path=Path(ai4i) if ai4i else AI4I_DEFAULT,
            expose_docs=os.environ.get("SPINDLESAGE_EXPOSE_DOCS", "1") not in ("0", "false"),
            sound_providers=tuple(p.strip() for p in providers if p.strip()),
            sound_ai_per_hour=_whole_number("SPINDLESAGE_SOUND_AI_PER_HOUR", 20),
            snapshot_days=_whole_number("SPINDLESAGE_SNAPSHOT_DAYS", 30),
            telegram_bot_token=os.environ.get("SPINDLESAGE_TELEGRAM_BOT_TOKEN", "").strip() or None,
            telegram_chat_id=os.environ.get("SPINDLESAGE_TELEGRAM_CHAT_ID", "").strip() or None,
            alert_repeat_min=_whole_number("SPINDLESAGE_ALERT_REPEAT_MIN", 5),
        )
