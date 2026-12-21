"""SpindleSage REST API.

Read-only by design towards machines: there is no endpoint that sends
anything to a PLC or CNC. Write endpoints only add telemetry, ask the agent
for a recommendation, or record human approval decisions, and every one of
those writes an audit record.
"""

# No "from __future__ import annotations" in this module: FastAPI must resolve
# the dependency aliases defined inside create_app() when routes are declared.

import base64
import binascii
import hashlib
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from apps.api.auth import ApiKeyRegistry
from apps.api.security import FailedAuthThrottle, SecurityMiddleware
from apps.api.services import Services, build_services
from apps.api.settings import Settings
from core.event_engine.approvals import ApprovalError
from core.event_engine.leaks import LeakAlertService
from core.event_engine.roles import Permission, Principal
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

API_VERSION = "0.1.0"
MIN_READINGS_FOR_AGENT = 10
DASHBOARD_DIST = Path(__file__).resolve().parents[1] / "dashboard" / "dist"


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


class LeakReport(BaseModel):
    severity: Literal["emergency", "warning"]
    area_percent: float = Field(ge=0, le=100)
    seconds_visible: float = Field(ge=0)
    simulated: bool = False
    snapshot: str = Field(min_length=1, max_length=600_000)  # base64 JPEG


def create_app(
    settings: Settings | None = None,
    services: Services | None = None,
    keys: ApiKeyRegistry | None = None,
    dashboard_dir: Path | None = None,
    throttle: FailedAuthThrottle | None = None,
    analysts: dict[str, AcousticAnalyst] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    services = services or build_services(settings)
    keys = keys if keys is not None else ApiKeyRegistry.from_file(settings.api_keys_file)
    analysts = analysts if analysts is not None else default_analysts()
    leaks = LeakAlertService(services.store, clock=services.approvals.clock)

    docs = settings.expose_docs
    app = FastAPI(
        title="SpindleSage API",
        version=API_VERSION,
        description="Evidence-grounded maintenance recommendations with human approval. "
        "All data in this research build is simulated or from synthetic benchmarks.",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.services = services
    app.add_middleware(SecurityMiddleware, throttle=throttle or FailedAuthThrottle())

    @app.exception_handler(ApprovalError)
    async def approval_error(_: Request, exc: ApprovalError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    def current_principal(
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> Principal:
        principal = keys.authenticate(x_api_key)
        if principal is None:
            raise HTTPException(status_code=401, detail="Missing or invalid API key")
        return principal

    def require(permission: Permission):
        def dependency(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
            if not principal.can(permission):
                raise HTTPException(
                    status_code=403,
                    detail=f"Role {principal.role} lacks permission {permission.value}",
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
            "data_nature": "synthetic",
            "demo_scenario": services.demo_scenario,
            "anomaly_monitor_calibration": services.monitor_calibration,
            "failure_risk_model": "loaded" if services.risk_model else "not loaded",
            "api_keys_configured": len(keys),
            "machine_control": "none (read-only towards machines)",
        }

    @app.get("/me")
    def me(principal: Annotated[Principal, Depends(current_principal)]) -> dict:
        return {
            "user_id": principal.user_id,
            "role": principal.role.value,
            "permissions": sorted(p.value for p in Permission if principal.can(p)),
        }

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
                    "pending_approvals": len(
                        services.store.list_approvals(status="pending", machine_id=machine_id)
                    ),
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
            "data_nature": "synthetic",
            "readings": [r.model_dump(mode="json") for r in readings],
        }

    @app.get("/machines/{machine_id}/status")
    def machine_status(machine_id: Machine, _: Reader) -> dict:
        frame = services.buffer.frame(machine_id, 60)
        latest = services.buffer.latest(machine_id, 1)
        anomaly = None
        if len(frame) >= MIN_READINGS_FOR_AGENT:
            anomaly = services.monitor.assess(frame).to_dict()
        return {
            "machine_id": machine_id,
            "latest_reading": latest[0].model_dump(mode="json") if latest else None,
            "anomaly": anomaly,
            "pending_approvals": len(
                services.store.list_approvals(status="pending", machine_id=machine_id)
            ),
        }

    @app.post("/telemetry", status_code=202)
    def ingest(
        batch: TelemetryBatch,
        _: Annotated[Principal, Depends(require(Permission.INGEST_TELEMETRY))],
    ) -> dict:
        accepted, rejected, warnings = 0, [], 0
        for reading in batch.readings:
            if reading.machine_id not in services.registry.machine_ids():
                rejected.append(
                    {"machine_id": reading.machine_id, "timestamp": reading.timestamp.isoformat(),
                     "issues": [{"rule": "unknown_machine", "severity": "error"}]}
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
            result, principal, mode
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
        return [
            {"id": "claude", "label": "Claude", "unavailable": None},
            {"id": "openai", "label": "OpenAI or compatible", "unavailable": openai_unavailable()},
        ]

    @app.post("/machines/{machine_id}/acoustic")
    def analyse_sound(
        machine_id: Machine,
        principal: Annotated[Principal, Depends(require(Permission.REQUEST_RECOMMENDATION))],
        body: AcousticRequest,
    ) -> dict:
        def load(encoded: str) -> tuple[bytes, dict, bytes]:
            data = base64.b64decode(encoded, validate=True)
            clip = read_wav(data)
            return data, measure(clip), spectrogram_png(clip)

        try:
            data, measurements, picture = load(body.recording)
            reference = load(body.reference) if body.reference else None
        except (AudioError, binascii.Error) as exc:
            detail = (
                str(exc) if isinstance(exc, AudioError) else "The recording is not valid base64"
            )
            raise HTTPException(status_code=422, detail=detail) from exc

        assessment, error, analyst = None, None, analysts.get(body.provider)
        if analyst is not None:
            machine = services.registry.get(machine_id)
            item = AcousticInput(
                machine=machine.model,
                measurements=measurements,
                spectrogram=picture,
                reference=reference[1] if reference else None,
                reference_spectrogram=reference[2] if reference else None,
            )
            try:
                assessment = analyst.assess(item).model_dump()
            except AnalystError as exc:
                error = str(exc)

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
                    "error": error,
                },
            )
        return {
            "machine_id": machine_id,
            "provider": body.provider,
            "model": analyst.model if analyst is not None else None,
            "measurements": measurements,
            "reference": reference[1] if reference else None,
            "spectrogram": base64.standard_b64encode(picture).decode("ascii"),
            "assessment": assessment,
            "error": error,
        }

    # -- camera leak alerts ---------------------------------------------------------------
    # Alerts tell people. There is no endpoint that stops a machine or closes a valve.

    CameraGateway = Annotated[Principal, Depends(require(Permission.INGEST_TELEMETRY))]

    @app.post("/machines/{machine_id}/camera")
    def camera_heartbeat(machine_id: Machine, _: CameraGateway, body: CameraHeartbeat) -> dict:
        leaks.camera_seen(machine_id, body.state, body.simulated)
        return {"ok": True}

    @app.post("/machines/{machine_id}/leak-alerts", status_code=201)
    def report_leak(machine_id: Machine, principal: CameraGateway, body: LeakReport) -> dict:
        try:
            picture = base64.b64decode(body.snapshot, validate=True)
        except binascii.Error:
            picture = b""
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
        return {"alerts": services.store.list_leak_alerts(), "cameras": leaks.cameras()}

    @app.get("/leak-alerts/{alert_id}/snapshot")
    def leak_snapshot(alert_id: str, _: Reader) -> dict:
        picture = services.store.leak_snapshot(alert_id)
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
    ) -> list[dict]:
        return services.store.audit_events(subject_id, limit, offset)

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
