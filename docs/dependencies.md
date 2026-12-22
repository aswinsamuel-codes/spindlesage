# Dependencies and licences

SpindleSage is Apache-2.0. Every dependency is checked for licence compatibility before it is added. Python versions are pinned in `uv.lock`, dashboard versions in `apps/dashboard/package-lock.json`.

Licences below come from the installed packages' own metadata and licence files (checked 2026-12-22 on Windows, versions from `uv.lock`), unless marked **not verified**. A summary for redistribution is in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## What gets installed

| Command | Installs |
|---|---|
| `uv sync` (default) | Runtime packages **plus the `dev` group**, which includes asyncua (LGPL) and OpenCV with FFmpeg (LGPL) |
| `uv sync --no-dev` | Runtime packages only: no asyncua, no OpenCV, no openai (35 packages on Linux) |
| `uv sync --no-dev --extra camera` | Adds OpenCV with FFmpeg |
| Docker `api` image | Runtime packages plus the `openai` and `oidc` extras |
| Docker `camera` image | Runtime packages plus OpenCV with FFmpeg |

`uv.lock` holds 71 third-party Python packages in total.

## LGPL and GPL parts

| Component | Licence | Where it comes in | What it means |
|---|---|---|---|
| **FFmpeg**, bundled inside `opencv-python-headless` wheels | LGPL 2.1 (as the wheel states) | `camera` extra, `dev` group, Docker camera image | Used unmodified as a separate library. Redistributing it (in an image or installer) needs its licence text, a notice, and a way to get its source. See below |
| **asyncua** | LGPL-3.0-or-later | `opcua` extra, `dev` group | Imported unmodified. Anyone distributing a modified asyncua must publish the changes under the LGPL. Not in `--no-dev` installs or Docker images |
| **GCC runtime** (libgfortran and others), statically linked in numpy and scipy wheels | GPL-3.0-or-later **with the GCC Runtime Library Exception 3.1** | Every install | The exception allows distribution with non-GPL code. Keep the wheel's licence file |
| About 40 other libraries bundled in OpenCV wheels (on Linux, for example libvpx, OpenSSL's libcrypto and libssl, bzip2, zlib, libpng, dav1d) | Each listed with its own licence in the wheel's `LICENSE-3RD-PARTY.txt`; not reviewed one by one | Camera extra, camera image | Ship that file with any redistributed image |

The asyncua and FFmpeg positions **need a final review by the project owner** before the first release of anything redistributable.

## Runtime

| Package | Licence | Purpose |
|---|---|---|
| numpy | BSD-3-Clause; bundled 0BSD, MIT, Zlib, CC0-1.0; OpenBLAS and LAPACK (BSD); GCC runtime (see above) | Arrays |
| scipy | BSD-3-Clause; bundled OpenBLAS, LAPACK, GCC runtime | Used by scikit-learn |
| pandas | BSD-3-Clause | Tabular data |
| scikit-learn | BSD-3-Clause | Models, metrics |
| xgboost | Apache-2.0 | Failure-risk model |
| nvidia-nccl-cu13 | **Not verified** (not installed on the checking computer). NVIDIA's own licence is expected; check before redistributing | Pulled in by xgboost on Linux only; about 200 MB |
| pydantic | MIT | Validation |
| fastapi | MIT | REST API (with starlette, BSD-3-Clause) |
| uvicorn | BSD-3-Clause | Server (with h11 MIT, click BSD-3-Clause) |
| paho-mqtt | EPL-2.0 OR BSD-3-Clause (used under BSD-3-Clause) | MQTT |
| anthropic | Apache-2.0 | Claude client, used only when Claude is turned on |

Other runtime packages (httpx2, httpcore2, anyio, jiter, sniffio, idna, joblib, threadpoolctl, python-dateutil, tzdata, typing-extensions, narwhals, opentelemetry-api, truststore, cloudpickle and others) are MIT, BSD, Apache-2.0 or PSF-2.0. `httpx2-jsfetch` was not installed on the checking computer: **licence not verified**.

## Optional extras

| Extra | Package | Licence | Purpose |
|---|---|---|---|
| `camera` | opencv-python-headless | Apache-2.0 (OpenCV); bundles FFmpeg (LGPL 2.1) | Camera leak watcher |
| `openai` | openai | Apache-2.0 | OpenAI or compatible sound check |
| `oidc` | PyJWT with `crypto` (cryptography Apache-2.0 OR BSD-3-Clause, cffi MIT-0, pycparser BSD-3-Clause) | MIT | Checks ID tokens for optional company sign-in. Only needed when `SPINDLESAGE_OIDC_ISSUER` is set: `uv sync --extra oidc` |
| `opcua` | asyncua (with cryptography Apache-2.0 OR BSD-3-Clause, aiosqlite MIT, sortedcontainers Apache-2.0, pytz MIT) | LGPL-3.0-or-later | OPC UA simulator and collector |

`certifi` (MPL-2.0) arrives with httpx, in the `dev` group only. MPL-2.0 allows use with Apache-2.0 code; changes to certifi's own files would have to stay MPL-2.0.

## Development only

| Package | Licence | Purpose |
|---|---|---|
| pytest, pytest-cov | MIT | Tests, coverage (coverage: Apache-2.0) |
| httpx | BSD-3-Clause | FastAPI test client |
| certifi | MPL-2.0 | Certificates for httpx |
| amqtt | MIT | In-process MQTT broker for tests |
| ruff | MIT | Lint and format |
| asyncua, opencv-python-headless, openai, pyjwt | as above | Tests of the optional parts |

## Dashboard (npm)

Only `react`, `react-dom` and `scheduler` (all MIT) are in the built dashboard. Everything else is a build or test tool.

| Package | Licence | Purpose |
|---|---|---|
| react, react-dom | MIT | UI |
| vite, @vitejs/plugin-react | MIT | Build |
| typescript | Apache-2.0 | Type checking |
| vitest, jsdom, @testing-library/* | MIT | Tests |
| lightningcss (via vite) | MPL-2.0 | CSS processing at build time only; not shipped |
| lru-cache | BlueOak-1.0.0 | Build only |
| mdn-data | CC0-1.0 | Build only |

From `package-lock.json`: 157 packages, mostly MIT and Apache-2.0.

## Redistributing an image or installer

Building and running SpindleSage for your own site is not redistribution. Handing an image, installer or appliance to anyone else is. Before that:

1. Include `LICENSE` and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md), plus the full licence texts that the bundled wheels carry in their `*.dist-info` folders (OpenCV's `LICENSE-3RD-PARTY.txt` includes FFmpeg's LGPL text).
2. For FFmpeg (LGPL 2.1): state that it is included and unmodified, and offer its source (for example, the exact OpenCV wheel version and where to get FFmpeg's matching source).
3. Do not ship asyncua in an image unless the owner has signed off.
4. Confirm the licence of `nvidia-nccl-cu13` and `httpx2-jsfetch`.
5. Pin base images to digests, and get the owner's release approval.

This is not legal advice. Have the final list checked before any release.

## Decisions

- **LangGraph not adopted (2026-11-21).** The agent's steps are fixed (gather evidence, reason, guard, fall back), so a plain Python workflow is simpler to audit. Revisit if the agent needs branching or multi-turn tool use.
- **SQLite before PostgreSQL (2026-11-21).** The standard-library sqlite3 module keeps the API to one file and one process.
- **Telegram through the standard library (2026-12-21).** Phone alerts use `urllib`; no new dependency.
