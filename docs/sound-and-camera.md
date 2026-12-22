# Machine sound and camera leak alerts

> **Experimental. Not validated on real machines. Not safety devices.** Both features only advise people. Neither can stop a machine, close a valve or approve anything. Keep your certified gas and leak detectors and follow the site's procedures.

**What has been tested:** simulated scenes and recorded test clips only. No real CCTV camera and no paid AI call have been used yet.

## Camera leak alerts

A separate program, the **watcher**, reads one fixed camera. It learns the dry floor for 10 seconds, then looks for a patch that stays and spreads. Video stays on the computer that runs the watcher. Only a small still picture of the watched area goes to SpindleSage, and only with an alert.

One watcher watches one camera for one machine. Several cameras per machine are not supported yet.

### 1. Prepare the camera or recorder (NVR/DVR)

Do these on the recorder or camera, usually in its web page. Ask whoever installed the CCTV if you are unsure.

1. **Turn on RTSP.** It is often under Network, Advanced or Ports. Note the RTSP port (usually 554).
2. **Create a view-only user** just for SpindleSage. Never use the admin account.
3. **Use the sub-stream** (the low-resolution second stream). The watcher does not need high resolution, and the sub-stream is lighter on the network.
4. Work out the stream address. Typical formats (**typical, check your model's manual**):

   | Make | Typical sub-stream address |
   |---|---|
   | Hikvision | `rtsp://<user>:<password>@<recorder-ip>:554/Streaming/Channels/102` (camera 1, sub-stream) |
   | Dahua, CP Plus | `rtsp://<user>:<password>@<recorder-ip>:554/cam/realmonitor?channel=1&subtype=1` |

5. If the password has special characters, encode them in the address: `@` becomes `%40`, `#` becomes `%23`. Other characters may need it too (`:` is `%3A`, `/` is `%2F`, `%` is `%25`).

The address contains a password. Treat it as a secret: keep it out of documents, tickets, chats and the command line.

### 2. Install the watcher

On the computer that will run it (it must reach the camera and the SpindleSage API):

```bash
uv sync --no-dev --extra camera
```

With Docker, use the `camera-1` service instead ([docker.md](docker.md#add-a-cctv-camera)).

### 3. Create a key for this camera

On the API computer, create an ingest key **bound to the camera's machine**, then restart the API:

```bash
uv run python -m apps.api.keys add --user camera-1 --role ingest --machine cnc-sim-01
```

A bound key can only report for that machine. A stolen camera key then cannot raise or hide alerts elsewhere.

### 4. Set the two secrets

The watcher reads the camera address **only** from `SPINDLESAGE_CAMERA_URL`. It refuses any camera address on the command line, because other programs and users on the computer can see a running command line. The watcher never prints the address.

```bash
export SPINDLESAGE_CAMERA_URL='rtsp://<user>:<password>@<recorder-ip>:554/Streaming/Channels/102'
```

```bash
export SPINDLESAGE_INGEST_KEY=paste-the-camera-key-here
```

In Windows PowerShell: `$env:SPINDLESAGE_CAMERA_URL = 'rtsp://...'` and `$env:SPINDLESAGE_INGEST_KEY = '...'`.

### 5. Check the camera first

```bash
uv run python -m integrations.camera --source stream --region 0,0.5,1,0.5 --check still.jpg
```

This connects **once**, saves one picture with the watched region drawn as a red box, prints the picture size and frame rate, and sends nothing to SpindleSage.

**Success:** it prints `The camera works.`, the size, the frame rate and `Saved still.jpg`.

**If it fails:** it says what to check (address, user, password, network, or no picture). It tries only once on purpose: **repeated wrong passwords can lock the camera account**. Correct the address before you try again.

### 6. Choose the region

`--region` is `x,y,width,height` as shares of the picture, from the top-left corner. `0,0.5,1,0.5` is the lower half. Each side must be at least 0.05.

- Choose floor near the machine where liquid would spread, and where people rarely stand.
- Keep floor markings, tiles or texture in the region. A very plain floor makes a cover or a moved camera harder to notice.
- Leave out windows, screens and lamps, whose brightness changes.

Open `still.jpg`, adjust `--region`, and run the check again until the box is right.

### 7. Start watching

Start it with the floor **dry and clear**:

```bash
uv run python -m integrations.camera --machine cnc-sim-01 --source stream --region 0,0.5,1,0.5 --api http://127.0.0.1:8000
```

Other options: `--min-area` (default 0.5, percent of the region) sets the smallest patch that counts; `--fps` (default 2) sets pictures checked per second. `--source` also takes `webcam`, `simulated`, or a video file; video files and `simulated` are reported as simulated.

To try it without a camera:

```bash
uv run python -m integrations.camera --machine cnc-sim-01 --source simulated
```

If the log warns that the key is sent over plain HTTP, the API is on another computer without HTTPS. Use an HTTPS address for `--api` on a real network.

### What the dashboard shows

| Camera state | Meaning | What to do |
|---|---|---|
| Learning the floor | The first 10 seconds. Leaks are not watched yet | Keep the floor dry and clear |
| Watching | "No change since the floor was learned at 14:02." It does **not** prove the floor is dry: a leak present while learning was learned as dry | Nothing. After a restart, check the floor once by eye |
| Watching, something changed | Something looks different but is not an alert yet | Look if convenient |
| Leak reported | An alert is open | See below |
| View blocked, not watching | The lens is covered, the lights changed, or a flood fills the view. **Leaks are NOT watched** | Uncover the lens or restore the lights. If the floor is dry, restart the watcher so it learns again |
| No video, not watching | The camera sends no pictures | Check the camera, cable and recorder |
| Offline, not watching | The watcher has not reported for 30 seconds | Check that the watcher is running and can reach the API |

A camera that is removed for good stays "Offline" until a maintenance lead clicks **Retire camera**. This is audited. If the watcher reports again, the camera comes back.

### When an alert appears

- **Emergency:** a patch is spreading. A red banner appears on every page. The browser beeps every 10 seconds until someone acknowledges it. Send someone now and follow the site's spill procedure.
- **Warning:** something has stayed on the floor for about a minute without spreading.

Browsers block sound until someone clicks the page. If you see **Turn sound on**, click it once. On a wall screen, check this after every restart of the browser.

A technician or maintenance lead acknowledges the alert in SpindleSage and writes what they found. Phone messages ([telegram.md](telegram.md)) cannot acknowledge.

### The wall screen

Sign in on a screen in the workshop with a **viewer** key and open **Wall screen** (`#/wall`). It shows each machine, its camera and open alerts in large text, with the beep. Nothing can be decided there. If it cannot reach the server for 15 seconds, it shows **CONNECTION LOST, not showing live alerts** and hides the old status.

### Pictures

- Each alert keeps two pictures: the **first** (never replaced, it is the evidence) and the **latest**.
- Only **technicians and maintenance leads** can open them, because they can show people. Viewers and the wall screen cannot.
- Pictures are deleted **30 days after the alert is acknowledged** (`SPINDLESAGE_SNAPSHOT_DAYS`, `0` keeps them). The alert and its audit record stay. Open alerts keep their pictures.
- Backups of the database still contain pictures that were in it when the backup was made. Delete old backups on the same schedule.

### Known limits

- A leak already present while the watcher learns is learned as dry.
- On a very plain floor, a moved camera or a cover of the same brightness can read as "Watching". Keep floor markings in view.
- A very slow, even darkening of the whole view can be missed.
- Lights switched off, or a camera switching between day and night mode, shows "View blocked". Leaks are not watched until the view is back or the watcher is restarted on a dry floor.
- It cannot see clear liquid that leaves the floor looking the same, mist, gas, or anything outside the region. Shadows and cleaning can cause false alerts.
- The limits were set on simulated scenes. Nothing is tuned on real video.

### Recording people

The camera can see people. Before you use it:

- Tell staff what is recorded and why. Put up signs.
- Keep pictures only as long as needed (the 30-day default, or shorter).
- Local law may apply, for example the GDPR in Europe or India's Digital Personal Data Protection Act. Get advice before use.

## Sound check

Open a machine as a technician or maintenance lead and find **Sound check**. Record up to 10 seconds or choose an audio file, and add a recording of the same machine while healthy if you have one. The server measures the sound (loudness, tones, knock indicators) and draws a spectrogram. Measurements are free and always available.

### AI interpretation (off by default, paid)

AI providers are **off** until the server names them in `SPINDLESAGE_SOUND_PROVIDERS` (for example `claude` or `claude,openai`). This is on purpose: calls cost money.

| Analyse with | Needs on the server | Leaves the server |
|---|---|---|
| Measurements only | nothing | nothing |
| Claude (paid) | `claude` in `SPINDLESAGE_SOUND_PROVIDERS`, and `ANTHROPIC_API_KEY` or `ant auth login` | measurements, spectrogram picture, machine model |
| OpenAI or compatible (paid) | `openai` in `SPINDLESAGE_SOUND_PROVIDERS`, the `openai` package, `OPENAI_API_KEY`, `SPINDLESAGE_OPENAI_MODEL`; optionally `OPENAI_BASE_URL` | the same |

The Docker image does not include the `openai` package, so OpenAI sound checks do not work there.

Limits:

- 10 sound checks a minute per user.
- 20 AI calls an hour for the whole server (`SPINDLESAGE_SOUND_AI_PER_HOUR`). Past that, AI is refused; measurements still work.
- Each Claude or OpenAI reply is capped at 16,000 tokens. The result shows the tokens used and the model that answered, and the audit trail records them.

Good to know:

- The AI never receives the audio, only the measurements and the picture. A reply that cites a measurement that does not exist is rejected.
- Sound above 8 kHz is not analysed. Browser recordings are compressed; use a WAV file for careful comparisons.
- Recordings are not stored. The audit trail keeps a hash and the outcome.
- Browsers allow the microphone only over HTTPS or on `127.0.0.1`.

## Measure how well they work

Two free tools measure the checks on your own recordings. Results describe that footage or those clips only. **They are not a safety validation.**

### Leak: Experiment D

Try it without footage:

```bash
uv run python -m experiments.exp_d_leak --simulated-demo
```

With your own recordings, write a manifest like [`experiments/exp_d_manifest.example.json`](../experiments/exp_d_manifest.example.json): a list of entries, each with `video` (a file path relative to the manifest, never a stream address), `region`, and `events` with `start_s`, `end_s` and `kind` (`leak` or `distractor`). Then:

```bash
uv run python -m experiments.exp_d_leak --manifest labels.json
```

It reports false alerts per hour, the miss rate, the median delay and the time not watching. An emergency from a leak's start to 30 seconds after its end counts as a hit. It is free and sends nothing.

### Sound: Experiment E

The manifest is one JSON object:

```json
{"machine": "pump-01", "reference": ["healthy1.wav"],
 "clips": [{"audio": "a.wav", "label": "normal"}, {"audio": "b.wav", "label": "anomaly"}]}
```

Clips must be 16-bit mono WAV, 1 to 10 seconds, 8 to 48 kHz. The free baseline:

```bash
uv run python -m experiments.exp_e_sound --manifest clips.json
```

Adding `--ai claude` is a **dry run** by default: it prints how many requests and tokens a live run could use, and calls nothing.

```bash
uv run python -m experiments.exp_e_sound --manifest clips.json --ai claude
```

`--live` makes **paid** calls. It needs `--max-requests` and `--max-tokens`, the provider named in `SPINDLESAGE_SOUND_PROVIDERS`, and a typed confirmation. It stops before any call that could pass a cap. **Do not run it without the owner's approval of the cost.**
