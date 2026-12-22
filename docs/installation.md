# Installation and running

This page installs SpindleSage directly on one computer with `uv`. To run it in containers on a server instead, see [docker.md](docker.md).

Tested on Windows 11 (8 GB RAM laptop) and in GitHub Actions on Ubuntu.

SpindleSage only recommends. It never controls machines. Its built-in telemetry is simulated, and its failure-risk model is trained on synthetic data.

## Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | 0.11+ | Python, packages and every command below. It downloads Python 3.12 for you |
| Node.js | 24 | Building the dashboard |
| Git | any recent | Getting the code |

## 1. Install

1. Get the code.

   ```bash
   git clone https://github.com/aswinsamuel-codes/spindlesage.git
   ```

   ```bash
   cd spindlesage
   ```

2. Install the Python packages.

   ```bash
   uv sync
   ```

   This also installs the test tools, OpenCV (camera) and asyncua (OPC UA). For a server without test tools, use `uv sync --no-dev` and add only the extras you need, for example `uv sync --no-dev --extra camera`. Licences: [dependencies.md](dependencies.md).

3. Check that everything works.

   ```bash
   uv run pytest
   ```

   **Success:** the last line says `passed` and no test `failed`. It takes a few minutes.

   **If it fails:** run `uv sync` again, then the tests again. If a test still fails, do not use this copy; report the failing test name.

## 2. Build the dashboard

```bash
cd apps/dashboard
```

```bash
npm ci
```

```bash
npm run build
```

```bash
cd ../..
```

**Success:** `apps/dashboard/dist/index.html` exists. In Windows PowerShell 5, run the commands one at a time as shown (it has no `&&`).

## 3. Get the benchmark dataset (optional)

```bash
uv run python datasets/download_scripts/download_ai4i.py
```

This downloads AI4I 2020 (CC BY 4.0, synthetic) and checks its SHA-256. Without it everything still runs, and `/health` says `"failure_risk_model": "not loaded"`.

## 4. Create API keys

Each person and each gateway gets its own key. A key is shown once; only its hash is stored.

```bash
uv run python -m apps.api.keys add --user alice --role technician
```

```bash
uv run python -m apps.api.keys add --user carol --role maintenance_lead
```

```bash
uv run python -m apps.api.keys add --user wall --role viewer
```

A camera or gateway key should be bound to its machine with `--machine` (repeat it for more machines; ingest keys only):

```bash
uv run python -m apps.api.keys add --user camera-1 --role ingest --machine cnc-sim-01
```

To see who has a key (never the keys themselves):

```bash
uv run python -m apps.api.keys list
```

Keys are read when the API starts. **Restart the API after adding a key.**

| Role | Can |
|---|---|
| `viewer` | Read status, telemetry, recommendations, approvals and leak alerts (not leak pictures). For the wall screen |
| `ingest` | Send telemetry, camera status and leak alerts, for its own machines if bound |
| `technician` | Read, see leak pictures, ask for recommendations and sound checks, acknowledge leak alerts, mark approved work as done |
| `maintenance_lead` | Everything a technician can, plus approve or reject, read the audit trail, retire cameras and send a test phone message |
| `admin` | Read, send telemetry (any machine) and read the audit trail. Cannot approve |

## 5. Start

With simulated data, for trying it out:

```bash
uv run python -m apps.api --demo-scenario spindle_overheat
```

For real gateways and cameras, leave out `--demo-scenario`:

```bash
uv run python -m apps.api
```

**Success:** the log shows `Uvicorn running on http://127.0.0.1:8000`. Open http://127.0.0.1:8000/dashboard/ and sign in with a key. API documentation: http://127.0.0.1:8000/docs.

The API listens on this computer only. For other computers, put an HTTPS reverse proxy in front ([docker.md](docker.md#use-it-from-other-computers) explains why).

Run **one** API process per database. Phone alerts and rate limits assume one process.

For a quick, throwaway demo instead, see [demo.md](demo.md).

## Settings

Settings are environment variables. All are optional. Without Docker, set them in the terminal that starts the API, then restart it:

```bash
export SPINDLESAGE_SNAPSHOT_DAYS=30
```

In Windows PowerShell: `$env:SPINDLESAGE_SNAPSHOT_DAYS = "30"`. With Docker they go in `.env` ([docker.md](docker.md)). The API refuses to start if a value is wrong, and the error says which value is wrong.

### API server

| Variable | Default | Meaning |
|---|---|---|
| `SPINDLESAGE_DATA_DIR` | `.spindlesage` | Folder for the database and API key file |
| `SPINDLESAGE_DB_PATH` | `<data dir>/spindlesage.db` | The database |
| `SPINDLESAGE_API_KEYS_FILE` | `<data dir>/api_keys.json` | API key hashes |
| `SPINDLESAGE_ENGINE` | `rules` | `rules` (free) or `claude` (paid, needs `ANTHROPIC_API_KEY`) |
| `SPINDLESAGE_DEMO_SCENARIO` | none | Preload **simulated** telemetry. Leave unset for real use |
| `SPINDLESAGE_APPROVAL_TTL_HOURS` | `8` | Hours before an approval request expires |
| `SPINDLESAGE_AI4I_PATH` | `datasets/raw/ai4i2020/ai4i2020.csv` | Dataset for the failure-risk model |
| `SPINDLESAGE_EXPOSE_DOCS` | `1` | `0` hides `/docs` and `/openapi.json` |
| `SPINDLESAGE_SOUND_PROVIDERS` | empty | Comma list of `claude`, `openai`. **Empty means AI sound checks are off**; measurements still work |
| `SPINDLESAGE_SOUND_AI_PER_HOUR` | `20` | AI sound checks per hour for the whole server |
| `SPINDLESAGE_SNAPSHOT_DAYS` | `30` | Delete leak pictures this many days after the alert was acknowledged. `0` keeps them |
| `SPINDLESAGE_TELEGRAM_BOT_TOKEN` | none (off) | Phone alerts. **A secret.** Set it together with the chat ID, or neither ([telegram.md](telegram.md)) |
| `SPINDLESAGE_TELEGRAM_CHAT_ID` | none (off) | The number of the Telegram chat that receives phone alerts |
| `SPINDLESAGE_ALERT_REPEAT_MIN` | `5` | Minutes between leak emergency reminders in the first hour, 1 to 60. After the first hour, every 30 minutes (or this value, if larger) |
| `ANTHROPIC_API_KEY` | none | **A secret.** For the Claude engine and Claude sound checks. Paid |
| `OPENAI_API_KEY` | none | **A secret.** For OpenAI sound checks. Paid. Needs `uv sync --extra openai` (the default `uv sync` includes it) |
| `SPINDLESAGE_OPENAI_MODEL` | none | The OpenAI model for sound checks. Must accept images and JSON schemas |
| `OPENAI_BASE_URL` | OpenAI | Another server with an OpenAI-compatible API (read by the `openai` package) |

> **Upgrade warning for `SPINDLESAGE_SNAPSHOT_DAYS`.** Deletion runs at every start and then daily. The first start of 0.2 deletes the pictures of every leak alert acknowledged 30 or more days ago. The alerts and their audit records stay. To keep the pictures, set `SPINDLESAGE_SNAPSHOT_DAYS=0` **before** the first start, or back up the database first.

### Gateways and camera watcher

| Variable | Default | Meaning |
|---|---|---|
| `SPINDLESAGE_INGEST_KEY` | none | **A secret.** The ingest key for a gateway or camera watcher |
| `SPINDLESAGE_CAMERA_URL` | none | **A secret** (it usually holds a password). The camera's stream address ([sound-and-camera.md](sound-and-camera.md)) |
| `SPINDLESAGE_MQTT_USERNAME`, `SPINDLESAGE_MQTT_PASSWORD` | none | MQTT broker sign-in ([integrations.md](integrations.md)) |

Never put secrets in files you share, in tickets or in chat. Never commit `.env`.

## Reproduce the experiments

```bash
uv run python -m experiments.exp_a_predictive --feature-set raw
```

```bash
uv run python -m experiments.exp_b_anomaly
```

```bash
uv run python -m experiments.exp_c_agent
```

Results go to `experiments/results/` (not committed). Published numbers are in [the experiment log](../research/experiment-log.md). Leak and sound evaluation (Experiments D and E): [sound-and-camera.md](sound-and-camera.md#measure-how-well-they-work).

## Live telemetry through OPC UA or MQTT (optional)

Start the API without `--demo-scenario`. Create an ingest key bound to the machines (see step 4) and set it:

```bash
export SPINDLESAGE_INGEST_KEY=paste-the-key-here
```

Then, in two more terminals, a simulated OPC UA cell and the collector:

```bash
uv run python -m integrations.opcua server --scenario torque_spike --speed 60
```

```bash
uv run python -m integrations.opcua collect
```

MQTT and real machines: [integrations.md](integrations.md).

## Use Claude for recommendations (optional, paid)

Set `ANTHROPIC_API_KEY` (or sign in with `ant auth login`), then:

```bash
uv run python -m apps.api --engine claude
```

If the key is missing or the call fails, the agent falls back to the free rule engine and records why. No live run of the Claude engine has been evaluated yet.

## Troubleshooting

| Problem | What to do |
|---|---|
| `Missing or invalid API key` | Create a key with `apps.api.keys`, then restart the API |
| The API stops at start with a message about a `SPINDLESAGE_` variable | Correct that variable. Telegram needs both variables or neither |
| Recommendation returns 409 | The machine has fewer than 10 readings. Use `--demo-scenario` or start a gateway |
| The dashboard shows "Not Found" | Build it (step 2) |
| Port 8000 in use | `uv run python -m apps.api --port 8001` |
| The log warns that "ingest keys can report for any machine" | Reissue those keys with `--machine` |
| Low memory | Run experiments with `--n-jobs 1` (the default), and not at the same time as the API |
