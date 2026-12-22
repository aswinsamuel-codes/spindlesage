# Architecture

SpindleSage 0.2.0 is a research build. It runs on one host with one API process, on simulated or synthetic data unless you connect real sources, and it has no path that can control a machine.

## System overview

```
                     READ-ONLY IN                                          PEOPLE DECIDE
 OPC UA servers --read------> OPC UA collector --ingest key--+
 MQTT broker ----subscribe--> MQTT bridge ------ingest key---+
 CCTV recorder --RTSP-------> camera watcher ---ingest key---+--> REST API (FastAPI, apps/api)
                              (video stays here; still           telemetry buffer (memory)
                               picture only with an alert)       anomaly monitor + speed rule
                                                                 operations agent --> Claude (optional)
 Dashboard and wall screen <--user key, same origin--------->    sound check --> Claude/OpenAI (optional)
                                                                 approvals, leak alerts, cameras
                                                                 hash-chained audit (SQLite)
                                                                 outbox --> Telegram (optional, send only)
```

Data flows towards SpindleSage. Decisions flow only to people: the agent proposes, a maintenance lead approves, and a person acts on the machine by hand. Phone messages only tell people to go and look.

## Components

| Layer | Package | Responsibility |
|---|---|---|
| Telemetry model | `core/telemetry` | `CncTelemetryReading` with hard physical limits (and optional `commanded_speed_rpm`); a bounded in-memory buffer per machine |
| Ingestion | `core/ingestion` | AI4I loader; validation (operating envelope, missing, future or out-of-order data) |
| Machine registry | `core/machine_registry` | Machine records, maintenance history, `command_includes_override` |
| Event engine | `core/event_engine` | Roles, approvals, leak alerts and cameras, the phone-alert outbox, SQLite store, audit trail |
| Simulator | `integrations/simulator` | CNC cell with jobs, tool changes, drift and labelled faults |
| Gateways | `integrations/mqtt`, `integrations/opcua`, `integrations/sink.py` | Read-only collection and forwarding |
| Camera | `integrations/camera` | Leak watcher and `--check` |
| Predictive | `intelligence/predictive` | Experiment A models; the XGBoost failure-risk model (synthetic data) |
| Anomaly | `intelligence/anomaly` | Threshold and Isolation Forest detectors, online monitor, speed-drift rule (`speed.py`) |
| Vision, acoustic | `intelligence/vision`, `intelligence/acoustic` | Leak detector (classical image processing, no trained model); sound measurements and AI analysts |
| Retrieval | `intelligence/retrieval` | BM25 over the maintenance manuals |
| Agent | `intelligence/agent` | Evidence tools, rule and Claude engines, evidence guard, fallback |
| Evaluation | `intelligence/evaluation` | Experiments A to E, run provenance |
| API | `apps/api` | Keys, endpoints, security middleware, Telegram sender, serving the dashboard |
| Dashboard | `apps/dashboard` | React + TypeScript UI, including the wall screen |

## The agent workflow

The operations agent is a **fixed-workflow agent**: the steps are written in plain Python, not chosen by a model, so every run can be audited. It does not use LangGraph.

```
gather_evidence()  -->  engine.recommend()  -->  check_recommendation()  -->  record + approvals
 TEL, VAL, ANO,         rules or Claude          guard: every claim cites      one approval request
 PRED, MACH, HIST,      (structured output)      real evidence                 per operational action
 DOC (BM25)                    |                         | fails
                               +---- EngineError -------> rule-based fallback (reason recorded)
```

The Claude engine makes one structured-output call (`claude-opus-5-5`) and has no tools.

## Speed drift

A spindle that slowly loses speed is nearly invisible without knowing the speed it was told to hold. In 0.2:

- Telemetry may carry `commanded_speed_rpm` (optional). The simulator fills it; the OPC UA collector reads an optional `CommandedSpeed` node (read only, like every node); MQTT carries it in the payload.
- `intelligence/anomaly/speed.py` compares measured with commanded speed: a direct ±5% limit for 3 samples, and a capped two-sided CUSUM for small lasting drifts. It settles for 10 s after a command change or a tool change.
- It runs only when the machine record says `command_includes_override: true`, meaning the commanded value already includes the operator's speed override. Otherwise, or with no command, the status is `not_assessed` with a reason; it never guesses.
- `drift` or `not_reached` sets `anomaly.alarm`, and the rule engine proposes an inspection at the next stop.
- The limits are judgement, tried on simulated data only. Experiments: `exp_b_anomaly --feature-sets contextual_speed` and `exp_c_agent --commanded-speed`.

## Leak alerts and cameras

- The watcher learns the dry floor, then reports `learning`, `clear`, `changed`, `alert`, `view_blocked` or `no_video` every 10 s. The API shows `offline` after 30 s of silence.
- Camera status is stored in SQLite (`camera_status`), so it survives an API restart. A camera removed for good stays "offline" until a maintenance lead retires it (audited).
- One open alert per machine. The first picture is never replaced; the latest is kept beside it, and only the key that opened the alert may update it.
- Pictures of acknowledged alerts are cleared after `SPINDLESAGE_SNAPSHOT_DAYS` (default 30), at start and daily. The row and audited picture hashes stay.

## Phone alerts: the outbox

- A message row is written to the `notifications` table **in the same transaction** as the alert or approval it is about, so neither exists without the other.
- One worker thread in the API sends due messages to Telegram, outside any transaction. Retries start at 5 s and double up to 5 minutes.
- Emergencies first and never held; at most 20 other messages an hour, then held with a summary.
- Delivery is at least once: a crash right after sending can cause a duplicate. Run one API process.
- Nothing is received from Telegram. Details: [telegram.md](telegram.md).

## Safety design

1. **No control path.** No API endpoint, gateway, watcher or agent action writes to a machine.
2. **Recommendations, not actions.** Every operational action becomes a pending approval request.
3. **Separation of duties.** Only maintenance leads decide, never on their own request. Admins cannot approve.
4. **Evidence or nothing.** Claims without valid citations are rejected, and the rule engine takes over.
5. **Traceability.** Recommendations, decisions, sound checks, leak alerts and camera retirement are audited; telemetry and heartbeats are not. Audit records are written in the same transaction, in a tamper-evident hash chain.
6. **Honest labels.** Simulated data, synthetic training data and experimental checks are labelled in the API, the dashboard and the documents.

## Charter stack vs 0.2.0

| Charter item | 0.2.0 | Reason |
|---|---|---|
| FastAPI, scikit-learn, XGBoost, React, TypeScript, uv, Ruff, Pytest, GitHub Actions | Used | |
| MQTT, OPC UA | Used (paho-mqtt, asyncua) | |
| LangGraph | Not used | The workflow is fixed; plain Python is easier to audit ([dependencies.md](dependencies.md)) |
| PostgreSQL / TimescaleDB | Not yet: SQLite and an in-memory telemetry buffer | One host, one process |
| MLflow | Not yet | Experiments write versioned `results.json` with provenance |
| Docker Compose | Files added, not yet built on a real host | [docker.md](docker.md) |
