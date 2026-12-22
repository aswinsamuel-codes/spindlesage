# Third-party notices

SpindleSage is licensed under the Apache License 2.0 ([LICENSE](LICENSE)). It uses the third-party components below, each under its own licence.

How this list was made (2026-12-22): package names and versions from `uv.lock` and `apps/dashboard/package-lock.json`; licences from each installed package's own metadata (`License-Expression`, licence classifiers) and bundled licence files. Entries marked **not verified** were not installed on the checking computer (Windows). This list is a summary. The full licence texts are in each package's `*.dist-info` folder and must accompany any redistribution. Details and open questions: [docs/dependencies.md](docs/dependencies.md).

## Notable components

| Component | Licence | Comes with | Note |
|---|---|---|---|
| FFmpeg | LGPL 2.1 | `opencv-python-headless` 5.1.0.95 (camera extra, dev group, Docker camera image) | Bundled unmodified as a shared library inside the wheel. Licence text: the wheel's `LICENSE-3RD-PARTY.txt`. Source: https://ffmpeg.org |
| Other libraries bundled in OpenCV wheels | Various, listed in the wheel's `LICENSE-3RD-PARTY.txt` | Same as above | Not reviewed one by one |
| asyncua 2.1.0 | LGPL-3.0-or-later | `opcua` extra, dev group | Not in `uv sync --no-dev` or the Docker images |
| GCC runtime library (libgfortran) | GPL-3.0-or-later WITH GCC-exception-3.1 | Statically linked in numpy and scipy wheels | Stated in their `LICENSE.txt` |
| OpenBLAS, LAPACK | BSD-style | Bundled in numpy and scipy wheels | Stated in their `LICENSE.txt` |
| nvidia-nccl-cu13 2.32.6 | **Not verified** | Required by xgboost on Linux, so in Docker images | Check NVIDIA's licence before redistributing |

## Python packages shipped at run time

Runtime packages and the optional extras (`camera`, `oidc`, `openai`, `opcua`), versions from `uv.lock`:

| Package | Version | Licence |
|---|---|---|
| aiosqlite | 0.22.1 | MIT |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anthropic | 2.12.0 | Apache-2.0 |
| anyio | 4.16.0 | MIT |
| asyncua | 2.1.0 | LGPL-3.0-or-later |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| cloudpickle | 3.1.3 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| docstring-parser | 0.18.0 | MIT |
| fastapi | 0.165.0 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore2 | 2.16.2 | BSD-3-Clause |
| httpx2 | 2.16.2 | BSD-3-Clause |
| httpx2-jsfetch | 1.0 | **Not verified** |
| idna | 3.20 | BSD-3-Clause |
| jiter | 0.19.0 | MIT |
| joblib | 1.6.0 | BSD-3-Clause |
| narwhals | 2.29.0 | MIT |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0, plus bundled parts above |
| nvidia-nccl-cu13 | 2.32.6 | **Not verified** (Linux only) |
| openai | 3.74.1 | Apache-2.0 |
| opencv-python-headless | 5.1.0.95 | Apache-2.0, plus bundled parts above |
| opentelemetry-api | 1.45.2 | Apache-2.0 |
| paho-mqtt | 2.2.0 | EPL-2.0 OR BSD-3-Clause (used under BSD-3-Clause) |
| pandas | 3.1.1 | BSD-3-Clause |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| pyjwt | 2.15.1 | MIT |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| pytz | 2026.6 | MIT |
| scikit-learn | 1.9.1 | BSD-3-Clause |
| scipy | 1.18.1 | BSD-3-Clause (classifier "BSD License"), plus bundled parts above |
| sniffio | 1.3.1 | MIT OR Apache-2.0 |
| sortedcontainers | 2.4.0 | Apache-2.0 |
| starlette | 1.10.0 | BSD-3-Clause |
| threadpoolctl | 3.8.0 | BSD-3-Clause |
| truststore | 0.10.5 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| tzdata | 2026.6 | Apache-2.0 |
| uvicorn | 0.54.0 | BSD-3-Clause |
| xgboost | 3.4.1 | Apache-2.0 |

## Development tools (not shipped)

amqtt, argon2-cffi, argon2-cffi-bindings, dacite, iniconfig, markdown-it-py, mdurl, pluggy, pwdlib, pytest, pytest-cov, pyyaml, rich, ruff, six, transitions and typer (MIT); httpcore, httpx, psutil and websockets (BSD); pygments (BSD-2-Clause); colorama (BSD); coverage (Apache-2.0); packaging (Apache-2.0 OR BSD-2-Clause); shellingham (ISC); **certifi (MPL-2.0)**.

## Dashboard

The built dashboard contains only react, react-dom and scheduler (MIT). Build and test tools include lightningcss (MPL-2.0), lru-cache (BlueOak-1.0.0), mdn-data (CC0-1.0) and packages under MIT, Apache-2.0, ISC and BSD licences; none of them is shipped.

## Container base images

The Docker images are built from `python:3.12.13-slim-trixie` (Debian) and add `libgomp1` (GCC runtime, GPL-3.0-or-later with the GCC Runtime Library Exception). The images therefore contain Debian packages under their own licences, listed in `/usr/share/doc/*/copyright` inside the image. Not reviewed.
