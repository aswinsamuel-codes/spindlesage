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

Company sign-in for people (OpenID Connect), off while SPINDLESAGE_OIDC_ISSUER is empty:
SPINDLESAGE_OIDC_ISSUER        the identity provider's issuer URL, exactly as it publishes it.
                               Needs the oidc extra: uv sync --extra oidc
SPINDLESAGE_OIDC_CLIENT_ID     the app registration's client ID
SPINDLESAGE_OIDC_CLIENT_SECRET its client secret. A secret: never logged, never sent to browsers
SPINDLESAGE_OIDC_REDIRECT_URL  public URL of this server's /auth/callback, as registered there
SPINDLESAGE_OIDC_ROLE_GROUPS   group=role pairs, comma separated; roles viewer, technician,
                               maintenance_lead, admin. People in no listed group get no access
SPINDLESAGE_OIDC_GROUPS_CLAIM  ID-token claim holding the groups, default groups
SPINDLESAGE_OIDC_SCOPES        default "openid profile email"
SPINDLESAGE_OIDC_PROVIDER_NAME button text on the sign-in page, default "company account"
SPINDLESAGE_OIDC_SESSION_HOURS how long a sign-in lasts, default 8, at most 168
SPINDLESAGE_OIDC_ALLOW_HTTP_LOCALHOST  0 (default); 1 allows plain-http provider and callback
                               URLs on localhost, for testing with a local provider only
SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE  1 (default); 0 keeps API keys for machines and the
                               wall-screen viewer only. Needs company sign-in
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from core.event_engine.roles import SSO_ROLES, Role
from core.ingestion.ai4i import DEFAULT_PATH as AI4I_DEFAULT

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def _whole_number(name: str, default: int) -> int:
    text = os.environ.get(name, "").strip()
    try:
        return int(text) if text else default
    except ValueError:
        raise ValueError(f"{name} must be a whole number") from None


def parse_role_groups(text: str) -> tuple[tuple[str, Role], ...]:
    """'Maint-Leads=maintenance_lead, Techs=technician' -> ((group, role), ...)."""
    pairs: dict[str, Role] = {}
    for item in text.split(","):
        if not item.strip():
            continue
        group, sep, role = item.rpartition("=")
        group, role = group.strip(), role.strip().lower()
        if not sep or not group:
            raise ValueError("SPINDLESAGE_OIDC_ROLE_GROUPS needs group=role pairs")
        if role not in {r.value for r in SSO_ROLES}:
            allowed = ", ".join(r.value for r in SSO_ROLES)
            raise ValueError(f"SPINDLESAGE_OIDC_ROLE_GROUPS: role must be one of {allowed}")
        if group in pairs and pairs[group] != Role(role):
            raise ValueError("SPINDLESAGE_OIDC_ROLE_GROUPS lists a group twice with two roles")
        pairs[group] = Role(role)
    return tuple(pairs.items())


def _web_url(name: str, url: str, allow_http_localhost: bool) -> None:
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in LOCAL_HOSTS
    if not parts.hostname or not (parts.scheme == "https" or (local and allow_http_localhost)):
        raise ValueError(
            f"{name} must be an https URL (plain http only for localhost, and only with "
            "SPINDLESAGE_OIDC_ALLOW_HTTP_LOCALHOST=1 for testing)"
        )
    if parts.query or parts.fragment:
        raise ValueError(f"{name} must not have a query or fragment")


def _text(name: str) -> str | None:
    return os.environ.get(name, "").strip() or None


def _switch(name: str, default: bool) -> bool:
    text = os.environ.get(name, "").strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be 1 or 0")


def _hours(name: str, default: float) -> float:
    text = os.environ.get(name, "").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"{name} must be a number of hours") from None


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
    # Company sign-in (OpenID Connect). Off while oidc_issuer is None.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = field(default=None, repr=False)
    oidc_redirect_url: str | None = None
    oidc_role_groups: tuple[tuple[str, Role], ...] = ()
    oidc_groups_claim: str = "groups"
    oidc_scopes: str = "openid profile email"
    oidc_provider_name: str = "company account"
    oidc_session_hours: float = 8.0
    oidc_allow_http_localhost: bool = False  # testing with a local provider only
    key_signin_for_people: bool = True

    @property
    def oidc_enabled(self) -> bool:
        return self.oidc_issuer is not None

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
        self._check_oidc()

    def _check_oidc(self) -> None:
        # Like the Telegram checks, these messages never contain the secret.
        if not self.oidc_enabled:
            if self.oidc_client_id or self.oidc_client_secret or self.oidc_redirect_url:
                raise ValueError("SPINDLESAGE_OIDC_ISSUER is missing; company sign-in needs it")
            if not self.key_signin_for_people:
                raise ValueError(
                    "SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE=0 needs company sign-in "
                    "(SPINDLESAGE_OIDC_ISSUER), or nobody could sign in to the dashboard"
                )
            return
        # Imported here: apps.api.oidc never imports PyJWT at module level.
        from apps.api.oidc import oidc_extra_missing

        if missing := oidc_extra_missing():
            raise ValueError(missing)
        for name, value in (
            ("SPINDLESAGE_OIDC_CLIENT_ID", self.oidc_client_id),
            ("SPINDLESAGE_OIDC_CLIENT_SECRET", self.oidc_client_secret),
            ("SPINDLESAGE_OIDC_REDIRECT_URL", self.oidc_redirect_url),
        ):
            if not value:
                raise ValueError(f"{name} is missing; company sign-in needs it")
        if not self.oidc_role_groups:
            raise ValueError(
                "SPINDLESAGE_OIDC_ROLE_GROUPS is empty, so nobody could sign in. "
                "Map at least one group to a role"
            )
        _web_url("SPINDLESAGE_OIDC_ISSUER", self.oidc_issuer, self.oidc_allow_http_localhost)
        _web_url(
            "SPINDLESAGE_OIDC_REDIRECT_URL", self.oidc_redirect_url, self.oidc_allow_http_localhost
        )
        if not urlsplit(self.oidc_redirect_url).path.endswith("/auth/callback"):
            raise ValueError("SPINDLESAGE_OIDC_REDIRECT_URL must end in /auth/callback")
        if "openid" not in self.oidc_scopes.split():
            raise ValueError("SPINDLESAGE_OIDC_SCOPES must include openid")
        if not self.oidc_groups_claim.strip():
            raise ValueError("SPINDLESAGE_OIDC_GROUPS_CLAIM must not be empty")
        if not 0 < self.oidc_session_hours <= 168:
            raise ValueError("SPINDLESAGE_OIDC_SESSION_HOURS must be more than 0 and at most 168")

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
            oidc_issuer=_text("SPINDLESAGE_OIDC_ISSUER"),
            oidc_client_id=_text("SPINDLESAGE_OIDC_CLIENT_ID"),
            oidc_client_secret=_text("SPINDLESAGE_OIDC_CLIENT_SECRET"),
            oidc_redirect_url=_text("SPINDLESAGE_OIDC_REDIRECT_URL"),
            oidc_role_groups=parse_role_groups(os.environ.get("SPINDLESAGE_OIDC_ROLE_GROUPS", "")),
            oidc_groups_claim=_text("SPINDLESAGE_OIDC_GROUPS_CLAIM") or "groups",
            oidc_scopes=_text("SPINDLESAGE_OIDC_SCOPES") or "openid profile email",
            oidc_provider_name=_text("SPINDLESAGE_OIDC_PROVIDER_NAME") or "company account",
            oidc_session_hours=_hours("SPINDLESAGE_OIDC_SESSION_HOURS", 8.0),
            oidc_allow_http_localhost=_switch("SPINDLESAGE_OIDC_ALLOW_HTTP_LOCALHOST", False),
            key_signin_for_people=_switch("SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE", True),
        )
