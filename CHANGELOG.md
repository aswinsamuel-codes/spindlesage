# Changelog

All notable changes are recorded here. Versions follow [Semantic Versioning](https://semver.org/); before 1.0, minor versions may change APIs.

## [0.2.0] - 2026-12-22

Research build. Built-in telemetry is simulated and models are trained on synthetic data. The sound and leak checks are experimental, not validated on real machines and not safety devices. SpindleSage only recommends; it never controls machines. No live AI run, real camera, real Telegram message or Docker build has been done for this release.

### Added

- **Speed drift check:** optional `commanded_speed_rpm` in telemetry (simulator, MQTT, and a read-only, optional `CommandedSpeed` OPC UA node). A deterministic rule beside the anomaly monitor reports `ok`, `drift`, `not_reached`, `settling`, `stopped` or `not_assessed`. It runs only when the machine record sets `command_includes_override: true`. Experiment B gains `--feature-sets contextual_speed`, Experiment C gains `--commanded-speed`. Limits are judgement, tried on simulated data only.
- **Camera leak alerts** (experimental): a watcher for a fixed CCTV camera, `--check` to test a camera once without sending anything, camera status that survives a restart, "Retire camera" for maintenance leads, and two pictures per alert (the first is kept as evidence).
- **Sound check** (experimental): measurements and a spectrogram of a machine recording, with optional Claude or OpenAI interpretation.
- **Phone alerts through Telegram** (off by default): leak alerts, emergency reminders, cameras that stop watching, and urgent approvals. Send only. `GET /notifications/status`, `POST /notifications/test`, and failure reasons on the dashboard.
- **Wall screen** (`#/wall`) for a viewer key, with a "CONNECTION LOST" warning.
- **Machine-bound ingest keys:** `apps.api.keys add ... --machine <id>`.
- **Evaluation tools:** Experiment D (leak replay on labelled video) and Experiment E (sound clips, free baseline; paid AI only with caps and confirmation).
- **Docker:** `Dockerfile`, `compose.yaml`, `.dockerignore`, `.env.example` and [docs/docker.md](docs/docker.md).
- **Demo launcher:** `scripts/demo.py`, with throwaway keys and a temporary database.
- API: `GET /audit?order=desc`, `GET /leak-alerts/{id}/snapshot?which=first|latest`, `POST /machines/{id}/camera/retire`; `notice` and `usage` in sound results; `notice`, `learned_utc` and `state_since_utc` in leak alert data.
- The emergency beep repeats every 10 seconds until acknowledged, with "Turn sound on" when the browser blocks it. Experimental badges, a favicon.
- `SECURITY.md`, `THIRD_PARTY_NOTICES.md`, [docs/telegram.md](docs/telegram.md), and a design proposal for a clip-on vibration sensor ([RFC 0001](docs/rfcs/0001-clip-on-vibration-sensor.md); nothing built).

### Changed

- **AI sound checks are off** unless named in `SPINDLESAGE_SOUND_PROVIDERS`.
- **Viewers can no longer open leak pictures** (403). Technicians and maintenance leads can.
- **Leak pictures are deleted** 30 days after the alert is acknowledged (`SPINDLESAGE_SNAPSHOT_DAYS`, `0` keeps them).
- `data_nature` is `synthetic` for preloaded demo data, `unverified` once real readings arrive, and `none` when there is no data.
- Replayed video files are reported as simulated ("Simulated or recorded video, not live").
- A camera that is unsure (covered lens, lights changed, flood) reports `view_blocked` and never `clear` until the dry floor is back for 5 seconds. "Watching" now says when the floor was learned.
- `anomaly.alarm` is now "detector or speed rule".
- New permission `manage_alerts` (maintenance leads): retire cameras, send a test phone message.
- The banner now reads: "Research build. Built-in demo data is simulated and models are trained on synthetic data. Not validated on real machines. SpindleSage only recommends; it never controls machines."
- The demo never calls a paid AI and never sends phone alerts.
- Version 0.2.0 in `pyproject.toml` and `/health`.

### Fixed

- A covered camera or a fast flood could return to "floor looks normal".
- Chunked request bodies were read in full; the 1 MiB limit now applies (413).
- Non-ASCII base64 gave HTTP 500, and `Infinity` or `NaN` in leak reports or telemetry gave 500 or was accepted; all now give 422. Validation errors no longer echo the input.
- The sound check accepted "possible anomaly" with no observations.
- Pending-approval counts included expired requests and stopped at 100.
- The audit page showed the oldest events; it now shows the newest.
- The Claude engine could report the previous call's token usage after a failed call.
- The camera watcher stopped on some network errors instead of retrying.

### Security

- Ingest keys can be bound to machines; the API warns at start about unbound ones.
- Leak pictures limited to technicians and leads, deleted on a schedule, with SQLite `secure_delete`.
- Camera addresses are refused on the command line and never printed.
- The Telegram token never appears in logs, errors or status.
- Sound checks limited to 10 a minute per user and 20 AI calls an hour; replies capped at 16,000 tokens; usage audited.
- Docker: non-root user, read-only file system, all capabilities dropped, port on 127.0.0.1 only.

### Upgrading from 0.1

1. **Back up** `.spindlesage/` (or the Docker volume) first.
2. **Pictures:** the first start deletes pictures of leak alerts acknowledged 30 or more days ago. To keep them, set `SPINDLESAGE_SNAPSHOT_DAYS=0` **before** starting 0.2.
3. **Upgrade the API before gateways and simulators.** A 0.1 API rejects `commanded_speed_rpm`.
4. The database upgrades itself on start. Old alerts and the audit chain stay valid.
5. **Run one API process** per database.
6. **AI sound checks** need `SPINDLESAGE_SOUND_PROVIDERS` (for example `claude`).
7. **Viewers** no longer see leak pictures.
8. Tools reading `data_nature` must accept `unverified` and `none`, not only `synthetic`.
9. Replayed video now reports simulated.
10. Reissue camera and gateway keys with `--machine` to bind them.

## [0.1.0] - 2026-11-22

First research release. **Research preview only:** all data is simulated or synthetic, and SpindleSage never controls machines.

### Added

- **Data and validation:** AI4I 2020 download with checksum and provenance metadata, a CNC telemetry schema with physical limits, and validation (operating envelope, missing, future and out-of-order data).
- **CNC cell simulator:** jobs, tool wear, ambient drift and four labelled fault types, plus named scenarios and live replay.
- **Experiment A:** failure prediction (threshold baseline, logistic regression, random forest, XGBoost) with a leakage guard, multi-seed protocol and provenance.
- **Experiment B:** anomaly detection (threshold vs Isolation Forest) with equal calibration, persistence alarms and event-level metrics.
- **Operations agent:** read-only evidence tools, BM25 retrieval over maintenance manuals, a rule engine and a Claude engine (`claude-opus-5-5`, structured outputs, refusal fallbacks), an evidence guard with deterministic fallback, and approval status.
- **REST API:** API-key roles, the human approval workflow (maintenance leads only, four-eyes rule, notes, expiry) and a hash-chained, tamper-evident audit trail.
- **Operations dashboard:** React + TypeScript; machines, telemetry charts, recommendations with citations, approvals and the audit trail.
- **Read-only gateways:** MQTT bridge (subscribe-only) and OPC UA collector (read-only), plus a simulated OPC UA server and an MQTT publisher.
- **Experiment C:** agent evaluation over 100 simulated cases in full and sensor-only context.
- **Security:** headers, strict CSP, body limit, failed-auth throttling, bandit, pip-audit and npm audit in CI, and a threat model.
- **Tests:** 238 Python tests (91% coverage, CI minimum 80%) and 14 dashboard tests.
- **Documentation:** architecture, installation, integrations, security, dependencies and licences, research report and experiment log.

### Known limitations

- No real-machine data, industrial pilot or user study.
- Experiment C has been run with the rule engine only; the Claude evaluation of H2 and H3 is pending.
- Speed drift is nearly undetectable without the commanded spindle speed.
- SQLite and an in-memory buffer instead of PostgreSQL/TimescaleDB; no MLflow, no Docker deployment.
- Not hardened for untrusted networks: needs TLS, SSO, OPC UA certificates and audit anchoring (see `docs/security.md`).
- `asyncua` (OPC UA extra) is LGPL-3.0; its use needs the project owner's sign-off before redistribution.

[0.2.0]: https://github.com/aswinsamuel-codes/spindlesage/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/aswinsamuel-codes/spindlesage/releases/tag/v0.1.0
