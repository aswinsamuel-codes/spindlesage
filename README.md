# SpindleSage

**An evidence-grounded AI operations agent for manufacturing.**

SpindleSage watches machine telemetry, spots abnormal patterns, estimates failure risk where the data supports it, and proposes maintenance actions with the evidence behind them. A person always decides.

> **Status: 0.2.0 research build.** Built-in demo data is simulated and models are trained on synthetic data. The sound and leak checks are experimental, not validated on real machines and not safety devices. SpindleSage only recommends; it never controls machines. No industrial deployment or savings are claimed.

**Core philosophy:** Observe → Understand → Predict → Recommend → Act → Verify.

## Documentation

| Read this | For |
|---|---|
| [Installation and settings](docs/installation.md) | Installing with `uv`, every setting, running the platform |
| [Docker](docs/docker.md) | Running it on a server with Docker Compose |
| [Demo](docs/demo.md) | A three-minute walkthrough |
| [Sound and camera](docs/sound-and-camera.md) | CCTV leak alerts, the sound check, the wall screen, evaluation tools |
| [Phone alerts](docs/telegram.md) | Telegram set-up |
| [Integrations](docs/integrations.md) | Read-only MQTT and OPC UA, speed drift |
| [Architecture](docs/architecture.md) | Components, the agent workflow, the safety design |
| [Security](docs/security.md) and [SECURITY.md](SECURITY.md) | Threat model and how to report a vulnerability |
| [Dependencies](docs/dependencies.md) and [notices](THIRD_PARTY_NOTICES.md) | Licences |
| [Research report](docs/research-report.md) and [experiment log](research/experiment-log.md) | Methods, results, limitations |
| [Changelog](CHANGELOG.md) | What changed, and how to upgrade |
| [Clip-on vibration sensor (RFC)](docs/rfcs/0001-clip-on-vibration-sensor.md) | A proposal; nothing built |
| [Project charter](docs/project-charter.md) | The original research plan |

## Quick start

Needs [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it) and Node.js 24.

```bash
git clone https://github.com/aswinsamuel-codes/spindlesage.git
```

```bash
cd spindlesage
```

```bash
uv sync
```

Build the dashboard once (see [installation.md](docs/installation.md#2-build-the-dashboard)), then start a throwaway demo:

```bash
uv run python scripts/demo.py
```

It prints the dashboard address and two temporary keys. The demo never calls a paid AI or sends phone alerts.

## What it does

- **Operations agent.** A fixed-workflow agent: gather evidence with read-only tools, reason with transparent rules or Claude (optional, paid), check that every claim cites real evidence, fall back to the rules if not. Every action other than monitoring becomes an approval request. It does not use LangGraph; the steps are plain Python so they can be audited.
- **Human approval and audit.** Only a maintenance lead approves, never their own request. Recommendations, decisions, sound checks, leak alerts and camera retirement go into a hash-chained audit trail; telemetry and heartbeats do not.
- **Anomaly detection and failure risk.** Threshold and Isolation Forest detectors calibrated on simulated healthy data, and an XGBoost model trained on the synthetic AI4I 2020 dataset.
- **Speed drift.** When telemetry carries the commanded spindle speed, and the machine record says it includes the operator's override, a simple rule flags a spindle that does not hold its speed. Otherwise it says "not assessed". Tested on simulated data only. [More](docs/architecture.md#speed-drift).
- **Read-only connectivity.** An MQTT bridge (subscribe only) and an OPC UA collector (read only) forward telemetry with an `ingest` key. That key can send telemetry, camera status and leak alerts, and nothing else; bind it to its machines with `--machine`. [More](docs/integrations.md).
- **CCTV leak alerts (experimental).** A watcher reads a fixed camera, keeps the video on site, and raises an alert when a patch on the floor spreads. It says plainly when it is not watching. [More](docs/sound-and-camera.md).
- **Sound check (experimental).** Measurements of a machine recording, with optional AI interpretation that is off by default. [More](docs/sound-and-camera.md#sound-check).
- **Phone alerts (off by default).** Short Telegram messages for leaks, blind cameras and urgent approvals. Send only: nobody can approve from a phone. Not a safety alarm. [More](docs/telegram.md).
- **Dashboard and wall screen.** React + TypeScript. Machines, telemetry charts, recommendations with clickable citations, approvals, the audit trail, and a large-text wall screen for the workshop.
- **Docker.** One image for the API and dashboard, one per camera watcher. Not yet built on a real host. [More](docs/docker.md).
- **Evaluation tools.** Experiments A to C (models, anomaly detection, agent) and D and E (leak and sound checks on your own recordings, free by default). [More](docs/sound-and-camera.md#measure-how-well-they-work).

## Safety principles

- Read-only machine connectivity. No PLC or CNC control, no control endpoint.
- No safety-critical decision is made by an LLM alone. Operational actions need human approval.
- Role-based access control and traceable audit records.
- Uncertainty is stated. Experimental checks are labelled as such and are not safety devices: keep certified gas and leak detectors and the site's procedures.

## Research question

> Can a context-aware AI agent combine machine telemetry, predictive models, anomaly detection, machine history and maintenance documentation to generate reliable, evidence-grounded operational recommendations?

| ID | Hypothesis |
|----|------------|
| H1 | On the selected benchmark datasets, machine-learning models identify failure patterns more effectively than simple threshold-based approaches. |
| H2 | Adding machine history and maintenance context improves recommendation quality compared with current sensor readings alone. |
| H3 | Structured model outputs and evidence retrieval reduce unsupported AI recommendations. |
| H4 | Human approval and audit mechanisms prevent unauthorized operational actions in the proposed workflow. |

Results so far, all on simulated or synthetic data: [research report](docs/research-report.md) and [experiment log](research/experiment-log.md).

## Datasets

| Dataset | Role | Nature | Licence | Source |
|---------|------|--------|---------|--------|
| UCI AI4I 2020 Predictive Maintenance | Primary | **Synthetic** | CC BY 4.0 | https://doi.org/10.24432/C5HS5C |
| NASA PCoE Turbofan Engine Degradation Simulation | Secondary | Simulated | To be verified | https://zenodo.org/records/15346912 |

Datasets are never committed. Their source, version, checksum and preprocessing are recorded in `datasets/metadata/`.

```bash
uv run python datasets/download_scripts/download_ai4i.py
```

## Experiments

```bash
uv run python -m experiments.exp_a_predictive --seeds 0
```

```bash
uv run python -m experiments.exp_b_anomaly --seeds 0
```

```bash
uv run python -m experiments.exp_c_agent
```

```bash
uv run python -m experiments.exp_d_leak --simulated-demo
```

Experiment B also takes `--feature-sets raw contextual contextual_speed`, and C takes `--commanded-speed`. Experiment E needs your own sound clips. Results go to `experiments/results/`. Paid runs (`--engines claude`, `--live`) ask before spending.

## Repository layout

```
apps/api/                 FastAPI backend, API keys, Telegram sender
apps/dashboard/           React + TypeScript dashboard and wall screen
core/                     Telemetry, ingestion, machine registry, approvals, leak alerts, outbox, audit
intelligence/             Predictive, anomaly (incl. speed rule), agent, retrieval, vision, acoustic, evaluation
integrations/             MQTT, OPC UA, simulator, camera watcher
experiments/              Experiments A to E
datasets/                 Metadata and download scripts (no data committed)
knowledge/                Illustrative maintenance manuals for the simulated cell
docs/, research/, tests/, scripts/
Dockerfile, compose.yaml  Container set-up
```

## Development

```bash
uv run ruff check .
```

```bash
uv run pytest
```

CI also runs bandit, pip-audit and npm audit. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE). Third-party licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
