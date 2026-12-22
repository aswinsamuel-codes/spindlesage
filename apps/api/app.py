"""SpindleSage REST API.

Read-only by design towards machines: there is no endpoint that sends
anything to a PLC or CNC. Write endpoints only add telemetry, ask the agent
for a recommendation, or record human approval decisions, and every one of
those writes an audit record.
"""

# No "from __future__ import annotations" in this module: FastAPI must resolve
# the dependency aliases defined inside create_app() when routes are declared.

import asyncio
import base64
import hashlib
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from apps.api.auth import ApiKeyRegistry
from apps.api.oidc import HttpFn, OidcClient, OidcError, urllib_http
from apps.api.security import (
    BodyLimitMiddleware,
    FailedAuthThrottle,
    RateLimit,
    SecurityMiddleware,
)
from apps.api.services import Services, build_services
from apps.api.sessions import SAFE_METHODS, SessionStore, csrf_matches, csrf_token_for
from apps.api.settings import Settings
from apps.api.telegram import TelegramSender
from core.event_engine.approvals import ApprovalError
from core.event_engine.leaks import LeakAlertService
from core.event_engine.notifications import Outbox
from core.event_engine.roles import (
    KEY_ONLY_ROLES,
    SSO_USER_PREFIX,
    Permission,
    Principal,
    RoleConflictError,
    role_for_groups,
)
from core.telemetry.schema import CncTelemetryReading
from intelligence.acoustic.analysts import (
    AcousticAnalyst,
    AcousticInput,
    AnalystError,
    default_analysts,
    openai_unavailable,
)
from intelligence.acoustic.features import AudioError, measure, read_wav, spectrogram_png
from intelligence.agent.agent import OperationsAgent
from intelligence.agent.tools import AgentContext

log = logging.getLogger("spindlesage.api")

API_VERSION = "0.2.0"
MIN_READINGS_FOR_AGENT = 10
EXPERIMENTAL_NOTICE = "Experimental. Not validated on real machines. Not a safety device."
RESEARCH_NOTICE = (
    "Research build. Built-in demo data is simulated and models are trained on synthetic data. "
    "Not validated on real machines. SpindleSage only recommends; it never controls machines."
)
SOUND_PROVIDERS = {"claude": "Claude", "openai": "OpenAI or compatible"}
SOUND_PER_MINUTE = 10  # per user
SNAPSHOT_EXPIRY_EVERY_S = 24 * 3600
DASHBOARD_DIST = Path(__file__).resolve().parents[1] / "dashboard" / "dist"
LOGIN_COOKIE_S = 600
LOGIN_STARTS_PER_MINUTE = 30  # per client address; a shift behind one proxy still fits


class _HideCallbackQuery(logging.Filter):
    """Keep the one-time code and state of /auth/callback out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2]
            if "/auth/callback?" in path:
                record.args = (*args[:2], path.split("?", 1)[0] + "?[hidden]", *args[3:])
        return True


def _hide_callback_query_in_access_log() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _HideCallbackQuery) for f in access.filters):
        access.addFilter(_HideCallbackQuery())


class TelemetryBatch(BaseModel):
    readings: list[CncTelemetryReading] = Field(min_length=1, max_length=1000)


class RecommendationRequest(BaseModel):
    mode: Literal["full", "sensor_only"] = "full"


class DecisionRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class AcousticRequest(BaseModel):
    """Base64 WAV clips, 16-bit mono, up to 10 seconds each."""

    recording: str = Field(min_length=1)
    reference: str | None = None
    provider: Literal["none", "claude", "openai"] = "none"


class CameraHeartbeat(BaseModel):
    state: Literal["learning", "clear", "changed", "alert", "view_blocked", "no_video"]
    simulated: bool = False
    learned_utc: AwareDatetime | None = None  # when the watcher learned the dry floor

    @field_validator("learned_utc")
    @classmethod
    def _to_utc(cls, value: AwareDatetime | None) -> AwareDatetime | None:
        try:
            return value.astimezone(UTC) if value else None
        except OverflowError:
            raise ValueError("the date is out of range") from None


class LeakReport(BaseModel):
    severity: Literal["emergency", "warning"]
    area_percent: float = Field(ge=0, le=100, allow_inf_nan=False)
    seconds_visible: float = Field(ge=0, allow_inf_nan=False)
    simulated: bool = False
    snapshot: str = Field(min_length=1, max_length=600_000)  # base64 JPEG


def decode_base64(text: str, what: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except ValueError as exc:  # also raised for characters that are not ASCII
        raise HTTPException(status_code=422, detail=f"The {what} is not valid base64") from exc


def create_app(
    settings: Settings | None = None,
    services: Services | None = None,
    keys: ApiKeyRegistry | None = None,
    dashboard_dir: Path | None = None,
    throttle: FailedAuthThrottle | None = None,
    analysts: dict[str, AcousticAnalyst] | None = None,
    send_alert: Callable[[str], None] | None = None,
    oidc_http: HttpFn | None = None,
    wall_clock: Callable[[], float] = time.time,
) -> FastAPI:
    settings = settings or Settings.from_env()
    services = services or build_services(settings)
    keys = keys if keys is not None else ApiKeyRegistry.from_file(settings.api_keys_file)
    if analysts is None:
        analysts = default_analysts(settings.sound_providers)
    if send_alert is None and settings.telegram_bot_token:
        send_alert = TelegramSender(settings.telegram_bot_token, settings.telegram_chat_id)
    clock = services.approvals.clock
    outbox = Outbox(services.store, send_alert, clock, settings.alert_repeat_min)
    services.approvals.outbox = outbox
    leaks = LeakAlertService(services.store, clock, outbox)
    sound_limit = RateLimit(SOUND_PER_MINUTE, 60)
    sound_ai_limit = RateLimit(settings.sound_ai_per_hour, 3600)
    alert_test_limit = RateLimit(3, 600)
    # /auth/login is public and each call holds a sign-in slot for 10 minutes: cap it per
    # address, so one client cannot fill every slot and lock everyone else out.
    login_start_limit = RateLimit(LOGIN_STARTS_PER_MINUTE, 60)
    throttle = throttle or FailedAuthThrottle()

    oidc: OidcClient | None = None
    sessions = SessionStore(services.store, settings.oidc_session_hours * 3600, wall_clock)
    if settings.oidc_enabled:
        oidc = OidcClient(
            issuer=settings.oidc_issuer,
            client_id=settings.oidc_client_id,
            client_secret=settings.oidc_client_secret,
            redirect_url=settings.oidc_redirect_url,
            scopes=settings.oidc_scopes,
            groups_claim=settings.oidc_groups_claim,
            http=oidc_http or urllib_http,
            clock=wall_clock,
            allow_http_localhost=settings.oidc_allow_http_localhost,
        )
        _hide_callback_query_in_access_log()
    # The dashboard sits next to /auth/callback, also behind a path prefix.
    base_path = urlsplit(settings.oidc_redirect_url or "/auth/callback").path[
        : -len("auth/callback")
    ]
    secure_cookies = urlsplit(settings.oidc_redirect_url or "https://x").scheme == "https"
    # __Host- cookies must be Secure, Path=/ and have no Domain: no other site can set them.
    session_cookie = ("__Host-" if secure_cookies else "") + "spindlesage_session"
    login_cookie = ("__Host-" if secure_cookies else "") + "spindlesage_login"

    if unbound := keys.unbound_ingest_users():
        log.warning(
            "These ingest keys can report for any machine: %s. Reissue them with --machine",
            ", ".join(unbound),
        )

    async def expire_snapshots_daily() -> None:
        while True:
            await asyncio.sleep(SNAPSHOT_EXPIRY_EVERY_S)
            try:
                await asyncio.to_thread(leaks.expire_snapshots, settings.snapshot_days)
            except Exception:
                log.exception("Could not delete old leak pictures; will try again tomorrow")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        leaks.expire_snapshots(settings.snapshot_days)
        if oidc is not None:
            sessions.delete_expired()  # sessions survive restarts; ended ones go here
        expiry = asyncio.create_task(expire_snapshots_daily())
        outbox.start()
        try:
            yield
        finally:
            expiry.cancel()
            with suppress(asyncio.CancelledError):
                await expiry
            await asyncio.to_thread(outbox.stop)
            services.store.close()

    docs = settings.expose_docs
    app = FastAPI(
        title="SpindleSage API",
        version=API_VERSION,
        description="Evidence-grounded maintenance recommendations with human approval. "
        + RESEARCH_NOTICE,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.services = services
    app.add_middleware(BodyLimitMiddleware)  # inside the next one, which adds the headers
    app.add_middleware(SecurityMiddleware, throttle=throttle)

    @app.exception_handler(ApprovalError)
    async def approval_error(_: Request, exc: ApprovalError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Without the input: it can be large, private, or a number JSON cannot express.
        detail = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    def current_principal(
        request: Request,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
        x_csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> Principal:
        session_token = request.cookies.get(session_cookie) if oidc else None
        if x_api_key or not session_token:
            principal = keys.authenticate(x_api_key)
            if principal is None:
                detail = "Missing or invalid API key"
                if oidc:
                    detail = "Sign in with your company account or an API key"
                raise HTTPException(status_code=401, detail=detail)
            if not settings.key_signin_for_people and principal.role not in KEY_ONLY_ROLES:
                raise HTTPException(
                    status_code=401,
                    detail="API-key sign-in is off for people here; "
                    "sign in with your company account",
                )
            return principal
        # Company sign-in: the browser sent the session cookie by itself, so a write must
        # also carry the CSRF token that only this dashboard's own script can read.
        session = sessions.get(session_token)
        if session is None:
            raise HTTPException(status_code=401, detail="Your sign-in has ended; sign in again")
        if request.method not in SAFE_METHODS and not csrf_matches(session_token, x_csrf_token):
            raise HTTPException(status_code=403, detail="Missing or wrong CSRF token")
        return Principal(session.user_id, session.role, auth="sso",
                         display_name=session.display_name)  # fmt: skip

    def require(*any_of: Permission):
        def dependency(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
            if not any(principal.can(permission) for permission in any_of):
                names = " or ".join(permission.value for permission in any_of)
                raise HTTPException(
                    status_code=403,
                    detail=f"Role {principal.role} lacks permission {names}",
                )
            return principal

        return dependency

    Reader = Annotated[Principal, Depends(require(Permission.READ))]

    def known_machine(machine_id: str) -> str:
        try:
            services.registry.get(machine_id)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"Unknown machine {machine_id}") from None
        return machine_id

    Machine = Annotated[str, Depends(known_machine)]

    # -- service --------------------------------------------------------------

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "version": API_VERSION,
            "engine": services.engine.name,
            "data_nature": services.buffer.data_nature(),
            "demo_scenario": services.demo_scenario,
            "anomaly_monitor_calibration": services.monitor_calibration,
            "failure_risk_model": "loaded" if services.risk_model else "not loaded",
            "api_keys_configured": len(keys),
            "company_sign_in": "on" if oidc else "off",
            "machine_control": "none (read-only towards machines)",
        }

    @app.get("/me")
    def me(request: Request, principal: Annotated[Principal, Depends(current_principal)]) -> dict:
        out = {
            "user_id": principal.user_id,
            "role": principal.role.value,
            "permissions": sorted(p.value for p in Permission if principal.can(p)),
            "auth": principal.auth,
            "display_name": principal.display_name,
        }
        if principal.auth == "sso":
            cookie = request.cookies.get(session_cookie)
            session = sessions.get(cookie)
            if session is not None:
                # Readable only by same-origin script; it goes back in X-CSRF-Token.
                # Derived from the cookie, so it reveals nothing about the cookie itself.
                out["csrf_token"] = csrf_token_for(cookie)
                out["session_expires_utc"] = datetime.fromtimestamp(
                    session.expires, UTC
                ).isoformat()
        return out

    # -- company sign-in (OpenID Connect) -------------------------------------------------

    @app.get("/auth/config")
    def auth_config() -> dict:
        """Public: what the sign-in page should offer. Nothing secret."""
        return {
            "company_sign_in": oidc is not None,
            "provider_name": settings.oidc_provider_name if oidc else None,
            "key_signin_for_people": settings.key_signin_for_people,
        }

    def audit_session(action: str, user_id: str, role: str, details: dict) -> None:
        with services.store.transaction() as conn:
            services.store.append_audit(
                conn,
                ts_utc=clock().isoformat(),
                actor=user_id,
                actor_role=role,
                action=action,
                subject_type="user",
                subject_id=user_id,
                details=details,
            )

    def back_to_dashboard(error: str | None = None) -> RedirectResponse:
        target = f"{base_path}dashboard/" + (f"#signin-error={error}" if error else "")
        response = RedirectResponse(target, status_code=303)
        response.delete_cookie(login_cookie, path="/", secure=secure_cookies, httponly=True)
        return response

    if oidc is not None:

        @app.get("/auth/login", include_in_schema=False)
        def auth_login(request: Request) -> Response:
            client = request.client.host if request.client else "unknown"
            if not login_start_limit.allow(client):
                return back_to_dashboard("busy")
            try:
                url, browser = oidc.start()
            except OidcError as exc:
                log.warning("Company sign-in could not start: %s", exc)
                return back_to_dashboard("unavailable" if exc.reason != "busy" else "busy")
            response = RedirectResponse(url, status_code=303)
            # Lax, because the provider sends the browser back with a top-level GET.
            response.set_cookie(
                login_cookie, browser, max_age=LOGIN_COOKIE_S, path="/",
                secure=secure_cookies, httponly=True, samesite="lax",
            )  # fmt: skip
            return response

        @app.get("/auth/callback", include_in_schema=False)
        def auth_callback(
            request: Request,
            code: str | None = None,
            state: str | None = None,
            error: str | None = None,
        ) -> Response:
            client = request.client.host if request.client else "unknown"
            if error or not code or not state:
                # The person cancelled, or the provider refused them.
                return back_to_dashboard("cancelled" if error else "failed")
            try:
                identity = oidc.finish(state, code, request.cookies.get(login_cookie))
            except OidcError as exc:
                throttle.record_failure(client)
                log.warning("Company sign-in failed from %s: %s", client, exc)
                return back_to_dashboard(exc.reason)
            # Matched on the provider's stable subject, never on a name or e-mail address.
            user_id = keys.user_for_sso_subject(identity.subject) or (
                SSO_USER_PREFIX + identity.subject
            )
            details = {
                "issuer": settings.oidc_issuer,
                "subject": identity.subject,
                "name": identity.name,
                "email": identity.email,
                "linked_key_user": not user_id.startswith(SSO_USER_PREFIX),
            }
            try:
                role, matched = role_for_groups(identity.groups, settings.oidc_role_groups)
            except RoleConflictError:
                role, matched, reason = None, (), "role_conflict"
            else:
                reason = "no_access"
            if role is None:
                throttle.record_failure(client)
                log.warning("Company sign-in refused for %s: %s", user_id, reason)
                audit_session("session.sign_in_refused", user_id, "none",
                              details | {"reason": reason})  # fmt: skip
                return back_to_dashboard(reason)
            token, session = sessions.create(user_id, role, identity.subject, identity.name)
            audit_session(
                "session.signed_in", user_id, role.value,
                details | {"groups_matched": list(matched),
                           "expires_utc": datetime.fromtimestamp(session.expires, UTC)
                           .isoformat()},
            )  # fmt: skip
            response = back_to_dashboard()
            # Strict: no other site can make the browser send it.
            response.set_cookie(
                session_cookie, token, max_age=int(sessions.lifetime_s), path="/",
                secure=secure_cookies, httponly=True, samesite="strict",
            )  # fmt: skip
            return response

        @app.get("/auth/session")
        def auth_session(request: Request) -> dict:
            """Whether this browser has a live session. Never 401, so opening the sign-in
            page does not count as a failed sign-in."""
            return {"signed_in": sessions.get(request.cookies.get(session_cookie)) is not None}

        @app.post("/auth/logout")
        def auth_logout(
            request: Request,
            x_csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
        ) -> Response:
            token = request.cookies.get(session_cookie)
            session = sessions.get(token)
            if session is not None:
                if not csrf_matches(token, x_csrf_token):
                    raise HTTPException(status_code=403, detail="Missing or wrong CSRF token")
                sessions.end(token)
                audit_session("session.signed_out", session.user_id, session.role.value,
                              {"subject": session.subject})  # fmt: skip
            response = JSONResponse({"signed_out": True})
            response.delete_cookie(session_cookie, path="/", secure=secure_cookies, httponly=True)
            return response

    # -- machines and telemetry --------------------------------------------------

    @app.get("/machines")
    def list_machines(_: Reader) -> list[dict]:
        out = []
        for machine_id in services.registry.machine_ids():
            latest = services.buffer.latest(machine_id, 1)
            out.append(
                {
                    **services.registry.get(machine_id).model_dump(mode="json"),
                    "readings_buffered": services.buffer.count(machine_id),
                    "last_reading_utc": latest[0].timestamp.isoformat() if latest else None,
                    "pending_approvals": services.approvals.count_pending(machine_id),
                }
            )
        return out

    @app.get("/machines/{machine_id}")
    def get_machine(machine_id: Machine, _: Reader) -> dict:
        return {
            **services.registry.get(machine_id).model_dump(mode="json"),
            "maintenance_history": [
                r.model_dump(mode="json") for r in services.registry.history(machine_id)
            ],
        }

    @app.get("/machines/{machine_id}/telemetry")
    def get_telemetry(
        machine_id: Machine, _: Reader, limit: Annotated[int, Query(ge=1, le=2880)] = 120
    ) -> dict:
        readings = services.buffer.latest(machine_id, limit)
        return {
            "machine_id": machine_id,
            "data_nature": services.buffer.data_nature(machine_id),
            "readings": [r.model_dump(mode="json") for r in readings],
        }

    @app.get("/machines/{machine_id}/status")
    def machine_status(machine_id: Machine, _: Reader) -> dict:
        frame = services.buffer.frame(machine_id, 60)
        latest = services.buffer.latest(machine_id, 1)
        anomaly = None
        if len(frame) >= MIN_READINGS_FOR_AGENT:
            machine = services.registry.get(machine_id)
            anomaly = services.monitor.assess(
                frame, command_includes_override=machine.command_includes_override
            ).to_dict()
        return {
            "machine_id": machine_id,
            "latest_reading": latest[0].model_dump(mode="json") if latest else None,
            "anomaly": anomaly,
            "pending_approvals": services.approvals.count_pending(machine_id),
        }

    @app.post("/telemetry", status_code=202)
    def ingest(
        batch: TelemetryBatch,
        principal: Annotated[Principal, Depends(require(Permission.INGEST_TELEMETRY))],
    ) -> dict:
        accepted, rejected, warnings = 0, [], 0
        for reading in batch.readings:
            if not principal.may_report_for(reading.machine_id):
                refused = "machine_not_allowed"
            elif reading.machine_id not in services.registry.machine_ids():
                refused = "unknown_machine"
            else:
                refused = None
            if refused:
                rejected.append(
                    {"machine_id": reading.machine_id, "timestamp": reading.timestamp.isoformat(),
                     "issues": [{"rule": refused, "severity": "error"}]}
                )  # fmt: skip
                continue
            outcome = services.buffer.add(reading)
            warnings += len(outcome.validation.warnings)
            if outcome.accepted:
                accepted += 1
            else:
                rejected.append(
                    {
                        "machine_id": reading.machine_id,
                        "timestamp": reading.timestamp.isoformat(),
                        "issues": [
                            {"rule": i.rule, "severity": str(i.severity), "message": i.message}
                            for i in outcome.validation.errors
                        ],
                    }
                )
        return {"accepted": accepted, "rejected": rejected, "warnings": warnings}

    # -- recommendations ------------------------------------------------------------

    @app.post("/machines/{machine_id}/recommendations", status_code=201)
    def create_recommendation(
        machine_id: Machine,
        principal: Annotated[Principal, Depends(require(Permission.REQUEST_RECOMMENDATION))],
        body: RecommendationRequest | None = None,
    ) -> dict:
        mode = (body or RecommendationRequest()).mode
        frame = services.buffer.frame(machine_id)
        if len(frame) < MIN_READINGS_FOR_AGENT:
            raise HTTPException(
                status_code=409,
                detail=f"Need at least {MIN_READINGS_FOR_AGENT} readings for {machine_id}; "
                f"have {len(frame)}",
            )
        context = AgentContext(
            readings=frame,
            anomaly_monitor=services.monitor,
            risk_model=services.risk_model,
            registry=services.registry,
            retriever=services.retriever,
        )
        result = OperationsAgent(context, services.engine).run(machine_id, mode)
        recommendation_id, approvals = services.approvals.record_recommendation(
            result,
            principal,
            mode,
            simulated=services.buffer.data_nature(machine_id) == "synthetic",
        )
        return {
            "recommendation_id": recommendation_id,
            **result.to_dict(),
            "approvals": approvals,
        }

    @app.get("/recommendations")
    def list_recommendations(
        _: Reader,
        machine_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 20,
    ) -> list[dict]:
        rows = services.store.list_recommendations(machine_id, limit)
        return [
            {
                k: row[k]
                for k in ("id", "machine_id", "created_utc", "requested_by", "engine", "mode",
                          "risk_level", "approval_status")
            }
            | {"summary": row["payload"]["recommendation"]["summary"]}
            for row in rows
        ]  # fmt: skip

    @app.get("/recommendations/{recommendation_id}")
    def get_recommendation(recommendation_id: str, _: Reader) -> dict:
        row = services.store.get_recommendation(recommendation_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Recommendation not found")
        return {
            **row,
            "approvals": services.store.list_approvals(recommendation_id=recommendation_id),
        }

    # -- sound --------------------------------------------------------------------------
    # Advisory only: a sound result never opens an approval or an action. The audio is
    # measured in memory and discarded; only its hash and the outcome are audited.

    @app.get("/acoustic/providers")
    def acoustic_providers(_: Reader) -> list[dict]:
        # Claude can sign in without an environment variable, so problems with its
        # credentials only show up when it is called.
        out = []
        for name, label in SOUND_PROVIDERS.items():
            problems = [] if name in analysts else [sound_provider_off(name)]
            if name == "openai" and (missing := openai_unavailable()):
                problems.append(missing)
            out.append({"id": name, "label": label, "unavailable": ". ".join(problems) or None})
        return out

    def sound_provider_off(name: str) -> str:
        label = SOUND_PROVIDERS[name]
        return f"{label} is off. To turn it on, add {name} to SPINDLESAGE_SOUND_PROVIDERS"

    @app.post("/machines/{machine_id}/acoustic")
    def analyse_sound(
        machine_id: Machine,
        principal: Annotated[Principal, Depends(require(Permission.REQUEST_RECOMMENDATION))],
        body: AcousticRequest,
    ) -> dict:
        if not sound_limit.allow(principal.user_id):
            raise HTTPException(
                status_code=429,
                detail=f"At most {SOUND_PER_MINUTE} sound checks a minute; wait a moment",
            )

        def load(encoded: str) -> tuple[bytes, dict, bytes]:
            data = decode_base64(encoded, "recording")
            clip = read_wav(data)
            return data, measure(clip), spectrogram_png(clip)

        try:
            data, measurements, picture = load(body.recording)
            reference = load(body.reference) if body.reference else None
        except AudioError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        assessment, usage, error, analyst = None, None, None, analysts.get(body.provider)
        if analyst is None and body.provider != "none":
            error = sound_provider_off(body.provider)
        if analyst is not None:
            if not sound_ai_limit.allow():
                raise HTTPException(
                    status_code=429,
                    detail=f"The server's limit of {settings.sound_ai_per_hour} AI sound checks "
                    "an hour is used up. Measurements without AI still work",
                )
            machine = services.registry.get(machine_id)
            item = AcousticInput(
                machine=machine.model,
                measurements=measurements,
                spectrogram=picture,
                reference=reference[1] if reference else None,
                reference_spectrogram=reference[2] if reference else None,
            )
            try:
                reply = analyst.assess(item)
                assessment, usage = reply.assessment.model_dump(), reply.usage
            except AnalystError as exc:
                error, usage = str(exc), exc.usage

        with services.store.transaction() as conn:
            services.store.append_audit(
                conn,
                ts_utc=services.approvals.clock().isoformat(),
                actor=principal.user_id,
                actor_role=principal.role.value,
                action="acoustic.analysed",
                subject_type="machine",
                subject_id=machine_id,
                details={
                    "provider": body.provider,
                    "model": analyst.model if analyst is not None else None,
                    "recording_sha256": hashlib.sha256(data).hexdigest(),
                    "had_reference": reference is not None,
                    "assessment": assessment["assessment"] if assessment else None,
                    "confidence": assessment["confidence"] if assessment else None,
                    "usage": usage,
                    "error": error,
                },
            )
        return {
            "notice": EXPERIMENTAL_NOTICE,
            "machine_id": machine_id,
            "provider": body.provider,
            "model": analyst.model if analyst is not None else None,
            "measurements": measurements,
            "reference": reference[1] if reference else None,
            "spectrogram": base64.standard_b64encode(picture).decode("ascii"),
            "assessment": assessment,
            "usage": usage,
            "error": error,
        }

    # -- camera leak alerts ---------------------------------------------------------------
    # Alerts tell people. There is no endpoint that stops a machine or closes a valve.

    def camera_gateway(
        machine_id: Machine,
        principal: Annotated[Principal, Depends(require(Permission.INGEST_TELEMETRY))],
    ) -> Principal:
        if not principal.may_report_for(machine_id):
            raise HTTPException(status_code=403, detail="This key may not report for this machine")
        return principal

    CameraGateway = Annotated[Principal, Depends(camera_gateway)]
    AlertManager = Annotated[Principal, Depends(require(Permission.MANAGE_ALERTS))]
    # The pictures can show people, so only those who check the floor: technicians and leads.
    PictureViewer = Annotated[Principal, Depends(require(Permission.COMPLETE_ACTION))]

    @app.post("/machines/{machine_id}/camera")
    def camera_heartbeat(machine_id: Machine, _: CameraGateway, body: CameraHeartbeat) -> dict:
        leaks.camera_seen(machine_id, body.state, body.simulated, body.learned_utc)
        return {"ok": True}

    @app.post("/machines/{machine_id}/camera/retire")
    def retire_camera(machine_id: Machine, principal: AlertManager) -> dict:
        leaks.retire_camera(machine_id, principal)
        return {"ok": True}

    @app.post("/machines/{machine_id}/leak-alerts", status_code=201)
    def report_leak(machine_id: Machine, principal: CameraGateway, body: LeakReport) -> dict:
        picture = decode_base64(body.snapshot, "snapshot")
        if not picture.startswith(b"\xff\xd8\xff"):
            raise HTTPException(status_code=422, detail="The snapshot must be a base64 JPEG")
        return leaks.report(
            machine_id,
            principal,
            severity=body.severity,
            area_percent=body.area_percent,
            seconds_visible=body.seconds_visible,
            simulated=body.simulated,
            snapshot=picture,
        )

    @app.get("/leak-alerts")
    def leak_alerts(_: Reader) -> dict:
        return {
            "notice": EXPERIMENTAL_NOTICE,
            "alerts": services.store.list_leak_alerts(),
            "cameras": leaks.cameras(),
        }

    @app.get("/leak-alerts/{alert_id}/snapshot")
    def leak_snapshot(
        alert_id: str, _: PictureViewer, which: Literal["latest", "first"] = "latest"
    ) -> dict:
        picture = services.store.leak_snapshot(alert_id, first=which == "first")
        if picture is None:
            raise HTTPException(status_code=404, detail="No picture for this alert")
        return {"jpeg": base64.standard_b64encode(picture).decode("ascii")}

    @app.post("/leak-alerts/{alert_id}/acknowledge")
    def acknowledge_leak(
        alert_id: str,
        principal: Annotated[Principal, Depends(require(Permission.COMPLETE_ACTION))],
        body: DecisionRequest,
    ) -> dict:
        return leaks.acknowledge(alert_id, principal, body.note)

    # -- phone alerts -----------------------------------------------------------------
    # Send only. Nothing is read from Telegram, so nobody can approve or acknowledge there.

    @app.get("/notifications/status")
    def notification_status(_: Reader) -> dict:
        return outbox.status()

    @app.post("/notifications/test", status_code=202)
    def test_notification(principal: AlertManager) -> dict:
        if not outbox.enabled:
            raise HTTPException(status_code=409, detail="Phone alerts are off on this server")
        if not alert_test_limit.allow():
            raise HTTPException(status_code=429, detail="At most 3 test messages in 10 minutes")
        with services.store.transaction() as conn:
            now = clock()
            outbox.enqueue_test(conn, now)
            services.store.append_audit(
                conn,
                ts_utc=now.isoformat(),
                actor=principal.user_id,
                actor_role=principal.role.value,
                action="notification.test_requested",
                subject_type="notification",
                subject_id="test",
                details={"channel": "telegram"},
            )
        return {"status": "queued"}

    # -- approvals ------------------------------------------------------------------

    @app.get("/approvals")
    def list_approvals(
        _: Reader,
        status: Literal["pending", "approved", "rejected", "expired", "completed"] | None = None,
        machine_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[dict]:
        services.approvals.expire_stale()
        return services.store.list_approvals(status=status, machine_id=machine_id, limit=limit)

    @app.post("/approvals/{approval_id}/approve")
    def approve(
        approval_id: str,
        principal: Annotated[Principal, Depends(current_principal)],
        body: DecisionRequest | None = None,
    ) -> dict:
        return services.approvals.decide(
            approval_id, principal, approve=True, note=(body or DecisionRequest()).note
        )

    @app.post("/approvals/{approval_id}/reject")
    def reject(
        approval_id: str,
        principal: Annotated[Principal, Depends(current_principal)],
        body: DecisionRequest | None = None,
    ) -> dict:
        return services.approvals.decide(
            approval_id, principal, approve=False, note=(body or DecisionRequest()).note
        )

    @app.post("/approvals/{approval_id}/complete")
    def complete(
        approval_id: str,
        principal: Annotated[Principal, Depends(current_principal)],
        body: DecisionRequest | None = None,
    ) -> dict:
        return services.approvals.complete(
            approval_id, principal, note=(body or DecisionRequest()).note
        )

    # -- audit ------------------------------------------------------------------------

    @app.get("/audit")
    def audit(
        _: Annotated[Principal, Depends(require(Permission.READ_AUDIT))],
        subject_id: str | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        order: Literal["asc", "desc"] = "asc",
    ) -> list[dict]:
        return services.store.audit_events(subject_id, limit, offset, order == "desc")

    @app.get("/audit/verify")
    def verify_audit(_: Annotated[Principal, Depends(require(Permission.READ_AUDIT))]) -> dict:
        return services.store.verify_audit_chain().to_dict()

    # -- dashboard ----------------------------------------------------------------------
    # The built React dashboard (npm run build in apps/dashboard) is served from the
    # same origin, so no CORS is needed. Static files carry no data; every data call
    # still goes through the authenticated endpoints above.
    if (dashboard_dir or DASHBOARD_DIST).is_dir():
        app.mount(
            "/dashboard",
            StaticFiles(directory=dashboard_dir or DASHBOARD_DIST, html=True),
            name="dashboard",
        )

        @app.get("/", include_in_schema=False)
        def root() -> RedirectResponse:
            return RedirectResponse("/dashboard/")

    return app
