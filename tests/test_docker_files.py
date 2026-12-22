"""Safety properties of the Docker files (no Docker needed: the files are only read)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apps.api import settings as settings_module
from apps.api.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
COMPOSE_TEXT = (ROOT / "compose.yaml").read_text(encoding="utf-8")
DOCKERIGNORE = (ROOT / ".dockerignore").read_text(encoding="utf-8")
ENV_EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")

CAMERA_VARIABLES = ("SPINDLESAGE_CAMERA_URL", "SPINDLESAGE_INGEST_KEY")


def _instructions(text: str) -> list[tuple[str, str]]:
    """Dockerfile instructions as (KEYWORD, arguments), continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    result = []
    for line in joined.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keyword, _, rest = line.partition(" ")
            result.append((keyword.upper(), rest.strip()))
    return result


INSTRUCTIONS = _instructions(DOCKERFILE)


def _stages() -> dict[str, list[tuple[str, str]]]:
    stages: dict[str, list[tuple[str, str]]] = {}
    current = None
    for keyword, rest in INSTRUCTIONS:
        if keyword == "FROM":
            current = rest.split(" AS ")[-1].strip() if " AS " in rest else rest
            stages[current] = []
        elif current is not None:
            stages[current].append((keyword, rest))
    return stages


STAGES = _stages()


def _compose() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(COMPOSE_TEXT)


def _dockerignore_patterns() -> set[str]:
    lines = (line.strip() for line in DOCKERIGNORE.splitlines())
    return {line for line in lines if line and not line.startswith("#")}


# -- Dockerfile ------------------------------------------------------------------


def test_runtime_targets_run_as_fixed_non_root_uid() -> None:
    for target in ("api", "camera"):
        users = [rest for keyword, rest in STAGES[target] if keyword == "USER"]
        assert users, f"stage {target} has no USER"
        uid = users[-1].split(":")[0]
        assert uid.isdigit() and int(uid) >= 1000, f"stage {target} must use a fixed UID"
    # The image's last stage (the default target) runs as that user too.
    last_user = [rest for keyword, rest in INSTRUCTIONS if keyword == "USER"][-1]
    assert not last_user.startswith(("0", "root"))
    assert list(STAGES)[-1] == "api"


def test_base_images_are_pinned_to_versions() -> None:
    images = re.findall(r"^ARG \w+_IMAGE=(\S+)$", DOCKERFILE, flags=re.MULTILINE)
    assert len(images) == 3
    for image in images:
        tag = image.rsplit(":", 1)[-1]
        assert re.search(r"\d+\.\d+", tag), f"{image} needs a specific version tag"
        assert "latest" not in image


def test_python_and_node_versions_match_the_project() -> None:
    python = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert re.search(rf"ARG PYTHON_IMAGE=python:{re.escape(python)}\.\d+-", DOCKERFILE)
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    node_major = re.search(r"node-version:\s*(\d+)", ci).group(1)
    assert re.search(rf"ARG NODE_IMAGE=node:{node_major}\.\d+\.\d+-", DOCKERFILE)


def test_dashboard_is_built_with_npm_ci() -> None:
    runs = [rest for keyword, rest in STAGES["dashboard"] if keyword == "RUN"]
    assert any(run.startswith("npm ci") for run in runs)
    assert "npm run build" in runs


def test_python_packages_are_locked_and_without_dev_group() -> None:
    syncs = [rest for keyword, rest in INSTRUCTIONS if keyword == "RUN" and "uv sync" in rest]
    assert len(syncs) == 2
    for sync in syncs:
        assert "--frozen" in sync and "--no-dev" in sync
    assert "--extra camera" not in " ".join(r for k, r in STAGES["deps-api"] if k == "RUN")
    assert "--extra camera" in " ".join(r for k, r in STAGES["deps-camera"] if k == "RUN")
    # Company sign-in works in the API image once configured; the camera never needs it.
    assert "--extra oidc" in " ".join(r for k, r in STAGES["deps-api"] if k == "RUN")
    assert "--extra oidc" not in " ".join(r for k, r in STAGES["deps-camera"] if k == "RUN")
    # The API target takes the venv without the camera extra.
    assert ("COPY", "--from=deps-api /opt/venv /opt/venv") in STAGES["api"]
    assert ("COPY", "--from=deps-camera /opt/venv /opt/venv") in STAGES["camera"]


def test_healthcheck_uses_python_on_health() -> None:
    checks = [rest for keyword, rest in STAGES["api"] if keyword == "HEALTHCHECK"]
    assert len(checks) == 1
    assert '"python"' in checks[0] and "/health" in checks[0]
    assert "curl" not in DOCKERFILE and "wget" not in DOCKERFILE


def test_nothing_secret_or_unneeded_is_copied() -> None:
    copies = [rest for keyword, rest in INSTRUCTIONS if keyword in ("COPY", "ADD")]
    assert not [rest for keyword, rest in INSTRUCTIONS if keyword == "ADD"]
    for copy in copies:
        sources = [p for p in copy.split()[:-1] if not p.startswith("--")]
        for source in sources:
            assert ".env" not in source, copy
            assert source not in (".", "./", "*"), f"copies the whole context: {copy}"
            for banned in ("tests", "research", "experiments", "datasets/raw", ".venv", ".git"):
                assert not source.startswith(banned), copy
    # No secrets through build arguments or baked-in environment variables.
    for keyword, rest in INSTRUCTIONS:
        if keyword in ("ARG", "ENV"):
            assert not re.search(r"KEY|TOKEN|SECRET|PASSWORD|CAMERA_URL", rest, re.I), rest


def test_data_lives_on_one_volume() -> None:
    assert ("VOLUME", '["/data"]') in [(k, r) for k, r in INSTRUCTIONS if k == "VOLUME"]
    assert "SPINDLESAGE_DATA_DIR=/data" in DOCKERFILE


# -- .dockerignore -----------------------------------------------------------------


def test_dockerignore_keeps_secrets_and_extras_out() -> None:
    patterns = _dockerignore_patterns()
    assert "*" in patterns  # allow-list: anything not re-included stays out
    for required in (
        ".env",
        ".env.*",
        "**/.env",
        "**/*.pem",
        "**/*.key",
        "**/api_keys*.json",
        ".spindlesage",
        ".git",
        ".claude",
        ".venv",
        "**/node_modules",
        "tests",
        "research",
        "experiments",
        "datasets/raw",
    ):
        assert required in patterns, required
    re_included = {p[1:] for p in patterns if p.startswith("!")}
    for never in (".env", "tests", "research", "experiments", "datasets", ".spindlesage"):
        assert not any(p.rstrip("/") == never for p in re_included), never


# -- compose.yaml --------------------------------------------------------------------


def test_compose_text_has_no_dangerous_settings() -> None:
    lowered = COMPOSE_TEXT.lower()
    for line in lowered.splitlines():
        code = line.split("#", 1)[0]
        assert "privileged" not in code
        assert "docker.sock" not in code
        assert "network_mode" not in code
        assert "pid:" not in code
        assert "cap_add" not in code


def test_compose_api_service_is_hardened() -> None:
    api = _compose()["services"]["api"]
    assert api["ports"] == ["127.0.0.1:8000:8000"]
    assert api["env_file"] == [{"path": ".env", "required": False}]
    assert api["restart"] == "unless-stopped"
    assert "spindlesage-data:/data" in api["volumes"]
    assert api["environment"]["SPINDLESAGE_DATA_DIR"] == "/data"
    assert api["build"]["target"] == "api"


def test_compose_camera_service() -> None:
    compose = _compose()
    camera = compose["services"]["camera-1"]
    assert camera["profiles"] == ["camera"]
    assert camera["build"]["target"] == "camera"
    assert "ports" not in camera
    command = camera["command"]
    assert command[command.index("--api") + 1] == "http://api:8000"
    for option in ("--machine", "--region", "--source"):
        assert option in command
    # The camera address is never on the command line: it usually contains a password.
    assert not any("://" in part for part in command if part != "http://api:8000")
    env_files = [entry["path"] for entry in camera["env_file"]]
    assert all(path.startswith(".env.") for path in env_files)  # git- and docker-ignored


def test_every_service_is_locked_down() -> None:
    compose = _compose()
    for name, service in compose["services"].items():
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert any(t.startswith("/tmp") for t in service.get("tmpfs", [])), name
        assert not service.get("privileged"), name
        assert "network_mode" not in service, name
        for volume in service.get("volumes", []):
            assert "docker.sock" not in volume, name
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), name
    assert set(compose["volumes"]) >= {"spindlesage-data"}


# -- .env.example --------------------------------------------------------------------


def _documented_settings() -> list[str]:
    return re.findall(r"^(SPINDLESAGE_[A-Z0-9_]+)", settings_module.__doc__, flags=re.MULTILINE)


def test_env_example_lists_every_setting() -> None:
    names = _documented_settings()
    assert len(names) >= 14  # guards against the pattern silently matching nothing
    source = Path(settings_module.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'"(SPINDLESAGE_[A-Z0-9_]+)"', source)) <= set(names)
    for name in (*names, *CAMERA_VARIABLES):
        assert re.search(rf"^(# )?{name}=", ENV_EXAMPLE, flags=re.MULTILINE), name


def test_env_example_has_no_values_for_secrets() -> None:
    assert "never commit" in ENV_EXAMPLE.lower()
    secrets = (
        "SPINDLESAGE_TELEGRAM_BOT_TOKEN",
        "SPINDLESAGE_TELEGRAM_CHAT_ID",
        "SPINDLESAGE_OIDC_CLIENT_SECRET",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        *CAMERA_VARIABLES,
    )
    for name in secrets:
        assert re.search(rf"^(# )?{name}=$", ENV_EXAMPLE, flags=re.MULTILINE), name
    assert not re.search(r"\d{6,}:[A-Za-z0-9_-]{20,}", ENV_EXAMPLE)  # a Telegram token
    assert not re.search(r"(rtsp|https?)://[^\s/]+:[^\s@]+@", ENV_EXAMPLE)  # user:pass@


def test_env_example_copied_as_is_gives_valid_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for line in ENV_EXAMPLE.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            monkeypatch.setenv(name, value)
    settings = Settings.from_env()
    assert settings.telegram_bot_token is None
    assert settings.engine == "rules"
    assert settings.sound_providers == ()
