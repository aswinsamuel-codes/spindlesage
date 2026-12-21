# Machine sound and camera leak alerts

Both features advise people. Neither can stop a machine, close a valve or open an approval. Neither has been validated on real machines, so don't rely on them as safety devices.

## Sound check

Open a machine as a technician or maintenance lead and find **Sound check**. Record up to 10 seconds or choose an audio file, and add a recording of the same machine while healthy if you have one. The server measures the sound (loudness, tones, knock indicators) and draws a spectrogram.

| Analyse with | Needs | Leaves the server |
|---|---|---|
| Measurements only | nothing, free | nothing |
| Claude (paid) | `ant auth login` or `ANTHROPIC_API_KEY` on the server | measurements, spectrogram, machine model |
| OpenAI or compatible (may be paid) | `uv sync --extra openai`, `OPENAI_API_KEY`, `SPINDLESAGE_OPENAI_MODEL` | the same |

For another server with an OpenAI-compatible API, also set `OPENAI_BASE_URL`. Its model must accept images and JSON schemas.

- The AI never receives the audio. It reads the measurements and the picture, and a reply that cites a measurement that doesn't exist is rejected.
- Sound above 8 kHz is not analysed. Browser recordings are compressed, so use a WAV file for careful comparisons.
- Recordings are not stored. The audit trail keeps a hash and the outcome.
- Browsers allow the microphone only over HTTPS or on `127.0.0.1`.

## Camera leak alerts

A separate watcher reads a fixed camera, learns the dry floor for 10 seconds, then looks for a patch that stays and spreads.

```bash
uv sync --extra camera
uv run python -m apps.api.keys add --user camera --role ingest   # restart the API after this
export SPINDLESAGE_INGEST_KEY=...     # PowerShell: $env:SPINDLESAGE_INGEST_KEY = "..."

uv run python -m integrations.camera --machine cnc-sim-01 --source simulated

export SPINDLESAGE_CAMERA_URL=...     # your camera's RTSP address
uv run python -m integrations.camera --machine cnc-sim-01 --source stream --region 0,0.5,1,0.5
```

`--source` also takes `webcam` or a video file. `--region` is x, y, width, height as shares of the picture; choose floor where people rarely stand. `--min-area` (default 0.5% of the region) sets the sensitivity.

- **Emergency:** a patch is spreading. A red banner appears on every page and the browser beeps until someone records what they found.
- **Warning:** something has stayed for a minute without spreading.
- **Not watching:** the dashboard says so when the view is blocked, the video stops or the watcher goes silent.

Video stays on the computer running the watcher. Only a still picture of the watched area is stored, with each alert, so it may show people. It is kept until the database is deleted.

**It can miss** clear liquid on a dark floor, mist, gas, very fast floods, very slow leaks and anything outside the picture. Shadows and cleaning can cause false alerts. Alerts appear only on an open dashboard: there is no phone, email or siren alert yet.
