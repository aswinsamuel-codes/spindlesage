# Running SpindleSage with Docker

This runs the API, the dashboard and optional camera watchers in containers on one server, for example a Linux virtual machine (VM) inside the factory network.

> **Not yet built on a real Docker host.** The `Dockerfile` and `compose.yaml` have been checked by automated tests that read them, but no image has been built or run yet. Go through [the first-build checklist](#first-build-checklist) the first time.

SpindleSage only recommends. Nothing in these containers can send a command to a machine.

## What you get

| Service | What it does | Starts with |
|---|---|---|
| `api` | API and dashboard, on port 8000 of **this server only** (`127.0.0.1`) | `docker compose up -d` |
| `camera-1` | Camera leak watcher for one camera and one machine | `docker compose --profile camera up -d` |

The database and API key hashes live in a Docker volume, `spindlesage_spindlesage-data`. Containers run as a normal user (not root), with a read-only file system and no extra privileges.

## 1. Install Docker on the VM

Follow Docker's own guide for your Linux version: https://docs.docker.com/engine/install/. You need Docker Engine with the Compose plugin; Compose 2.24 or newer is expected (for optional `env_file` entries).

Check:

```bash
docker compose version
```

**Success:** it prints a version number.

## 2. Get SpindleSage and make your settings file

```bash
git clone https://github.com/aswinsamuel-codes/spindlesage.git
```

```bash
cd spindlesage
```

```bash
cp .env.example .env
```

Open `.env` in a text editor. Every setting is optional and explained there and in [installation.md](installation.md#settings). For a first start you can leave it as it is.

The API image includes the Claude and OpenAI packages. AI sound checks stay off until you name a provider in `SPINDLESAGE_SOUND_PROVIDERS` and set its key (`ANTHROPIC_API_KEY` or `OPENAI_API_KEY`) in `.env`.

`.env` will hold secrets. Never commit it, e-mail it or paste it into a ticket.

## 3. Build

```bash
docker compose build
```

**Success:** it ends without `ERROR`. The first build downloads base images and packages and can take several minutes.

## 4. Create the first keys

Create an admin key, then keys for people. Each key is printed **once**; copy it somewhere safe.

```bash
docker compose run --rm --no-deps api python -m apps.api.keys add --user admin --role admin
```

```bash
docker compose run --rm --no-deps api python -m apps.api.keys add --user alice --role technician
```

```bash
docker compose run --rm --no-deps api python -m apps.api.keys add --user carol --role maintenance_lead
```

```bash
docker compose run --rm --no-deps api python -m apps.api.keys add --user wall --role viewer
```

Roles are explained in [installation.md](installation.md#4-create-api-keys).

## 5. Start

```bash
docker compose up -d
```

```bash
docker compose ps
```

**Success:** after about a minute and a half, `api` shows `healthy`. On the VM, open http://127.0.0.1:8000/dashboard/ or run:

```bash
curl http://127.0.0.1:8000/health
```

It should answer with `"status":"ok"`.

Keys are read at start. **After adding a key, restart the API:**

```bash
docker compose restart api
```

**If it is not healthy:** read the log (below). A message naming a `SPINDLESAGE_` variable means that setting in `.env` is wrong. Telegram needs both of its variables, or neither.

## Logs

```bash
docker compose logs -f api
```

Press Ctrl+C to stop following. SpindleSage is written not to log keys, the Telegram token or camera addresses, and tests check this. Still, check a log before you share it.

## Use it from other computers

The port is published on `127.0.0.1` only. **Do not change it to `0.0.0.0`.**

For other computers, put an **HTTPS reverse proxy** (for example Caddy or nginx) on the VM in front of `http://127.0.0.1:8000`. Ask your IT team for a certificate the factory's browsers trust. HTTPS matters because:

- API keys would otherwise cross the network in clear text.
- Browsers allow the microphone (Sound check) only over HTTPS.

Keep the VM on the factory network. Camera video then stays on site; only small alert pictures reach the database.

Behind a proxy, the API may see every user as the same address. Its failed sign-in limit (20 a minute per address) then applies to everyone together.

No proxy set-up has been tested with SpindleSage yet.

## The failure-risk model (optional)

The AI4I dataset is not in the image. Without it the API runs and `/health` says `"failure_risk_model": "not loaded"`.

To add it:

1. On a computer with `uv`, run `uv run python datasets/download_scripts/download_ai4i.py`.
2. Copy `datasets/raw/ai4i2020/ai4i2020.csv` to the same folder inside the `spindlesage` folder on the VM.
3. In `compose.yaml`, under `api` and `volumes`, remove the `# ` in front of `- ./datasets/raw/ai4i2020:/app/datasets/raw/ai4i2020:ro`.
4. Run `docker compose up -d`.

## Add a CCTV camera

Read [sound-and-camera.md](sound-and-camera.md) first: it explains RTSP, the view-only account, the sub-stream and the region.

1. Create a key bound to the camera's machine:

   ```bash
   docker compose run --rm --no-deps api python -m apps.api.keys add --user camera-1 --role ingest --machine cnc-sim-01
   ```

   Then `docker compose restart api`.

2. Create a file `.env.camera-1` next to `compose.yaml` with two lines (the camera secrets stay out of the API's `.env`):

   ```text
   SPINDLESAGE_CAMERA_URL=rtsp://<user>:<password>@<recorder-ip>:554/<stream path>
   SPINDLESAGE_INGEST_KEY=<the camera key>
   ```

3. In `compose.yaml`, under `camera-1` and `command`, set the machine after `--machine` and the region after `--region`.

4. Build the camera image:

   ```bash
   docker compose --profile camera build
   ```

5. Check the camera. This connects **once** and sends nothing:

   ```bash
   docker compose --profile camera run --rm --no-deps camera-1 --source stream --region 0,0.5,1,0.5 --check /checks/still.jpg
   ```

   Use the same region as in `compose.yaml`. Repeated wrong passwords can lock the camera account, so correct the address before trying again.

6. Copy the picture out of the volume and look at the red box:

   ```bash
   docker run --rm -v spindlesage_camera-checks:/checks:ro --entrypoint cat spindlesage-camera:local /checks/still.jpg > still.jpg
   ```

7. With the floor dry and clear, start watching:

   ```bash
   docker compose --profile camera up -d
   ```

   ```bash
   docker compose --profile camera logs -f camera-1
   ```

For more cameras, copy the `camera-1` block in `compose.yaml` to `camera-2` with its own `.env.camera-2`, machine and region. One watcher per machine.

The camera container talks to the API over Docker's internal network with plain HTTP, so it logs a warning about sending the key over HTTP. That traffic does not leave the VM.

## Back up

Stop the API so the database is not changing, back up the volume using the app's own image (it contains `tar`), then start again:

```bash
docker compose stop api
```

```bash
docker run --rm -v spindlesage_spindlesage-data:/data:ro --entrypoint tar spindlesage:local czf - -C /data . > spindlesage-data.tgz
```

```bash
docker compose start api
```

**Success:** `spindlesage-data.tgz` exists and is larger than a few kilobytes. It contains the database (with leak pictures and the audit trail) and the API key hashes: store it like a secret, and delete old backups on the same schedule as pictures ([sound-and-camera.md](sound-and-camera.md#pictures)).

## Restore

```bash
docker compose stop api
```

```bash
docker run --rm -i -v spindlesage_spindlesage-data:/data --entrypoint tar spindlesage:local xzf - -C /data < spindlesage-data.tgz
```

```bash
docker compose start api
```

Then check that `/audit/verify` (in the dashboard's Audit trail) says the chain is intact.

## Upgrade

1. Back up (above).
2. Read [CHANGELOG.md](../CHANGELOG.md), especially "Upgrading".
3. Get the new code:

   ```bash
   git pull
   ```

4. Rebuild and restart:

   ```bash
   docker compose build
   ```

   ```bash
   docker compose up -d
   ```

   Add `--profile camera` to both commands if you use cameras. The database upgrades itself on start.

## First-build checklist

The first time anyone builds this on a real host, check and record:

- [ ] `docker compose build` and `docker compose --profile camera build` finish.
- [ ] `docker compose run --rm --no-deps api id` shows uid `10001`, not root.
- [ ] Creating a key writes `/data/api_keys.json` in the volume, and the API reads it after a restart.
- [ ] `api` becomes `healthy`, `/health` answers, and the dashboard loads at `/dashboard/`.
- [ ] The API runs with the read-only file system: database writes, phone alerts, and a recommendation with the failure-risk model (needs `libgomp1`).
- [ ] The image size is acceptable. On Linux, xgboost pulls in `nvidia-nccl-cu13`, a wheel of about 200 MB ([dependencies.md](dependencies.md)).
- [ ] The camera `--check` works against a real recorder, and the picture copies out.
- [ ] Backup and restore work, and the audit chain verifies after a restore.
- [ ] The port is reachable from the VM only, and through the HTTPS proxy from other computers.

## Publishing an image

Building locally for your own site is fine. **Do not publish or hand out an image yet.** That needs, first:

- Third-party notices in the image, including FFmpeg (LGPL, inside OpenCV in the camera image). See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) and [dependencies.md](dependencies.md#redistributing-an-image-or-installer).
- Base images pinned to digests (`name:tag@sha256:...`), not only tags.
- The owner's release approval.
