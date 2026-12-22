"""Start a clean demo with one command (SYNTHETIC DATA).

    uv run python scripts/demo.py
    uv run python scripts/demo.py --scenario torque_spike --port 8001

Every run gets a new temporary database and two throwaway users, because the
person who asks for a recommendation may not approve it. Ctrl+C stops the
server and deletes the database. Settings are built here, not read from
SPINDLESAGE_* variables, so a demo never touches real data, calls a paid AI or
sends a phone alert.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import sys
import tempfile
import time
from pathlib import Path

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # running a file puts scripts/ on the path, not the repo

from apps.api.app import DASHBOARD_DIST, create_app  # noqa: E402
from apps.api.auth import ApiKeyRegistry  # noqa: E402
from apps.api.services import build_services  # noqa: E402
from apps.api.settings import Settings  # noqa: E402
from core.event_engine.roles import Role  # noqa: E402
from integrations.simulator.scenarios import DEMO_MACHINE, SCENARIOS  # noqa: E402

HOST = "127.0.0.1"  # not an option: throwaway keys must stay on this computer
DEMO_USERS = {"alice": Role.TECHNICIAN, "carol": Role.MAINTENANCE_LEAD}


def demo_settings(scenario: str, data_dir: Path) -> Settings:
    return Settings(
        db_path=data_dir / "spindlesage.db",
        api_keys_file=data_dir / "api_keys.json",
        engine="rules",
        demo_scenario=scenario,
    )


def create_demo_keys() -> tuple[ApiKeyRegistry, dict[str, str]]:
    """Return an in-memory registry and {user: key}. Nothing is written to disk."""
    registry, keys = ApiKeyRegistry(), {}
    for user, role in DEMO_USERS.items():
        registry, keys[user] = registry.with_key(user, role)
    return registry, keys


def check_dashboard() -> None:
    if not (DASHBOARD_DIST / "index.html").is_file():
        raise SystemExit(
            f"The dashboard is not built. In {DASHBOARD_DIST.parent} run:\n\n"
            "  npm ci && npm run build\n\n"
            "(In Windows PowerShell 5, run the two commands one after the other.)"
        )


def reserve_port(port: int) -> socket.socket:
    """Bind now, so a busy port is reported before the slow model setup."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        # Otherwise Windows may let two servers share a port.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except OSError as exc:
        sock.close()
        raise SystemExit(
            f"Port {port} is busy or not available. Choose another one, for example:\n\n"
            f"  uv run python scripts/demo.py --port {port + 1 if port < 65535 else 8000}"
        ) from exc
    return sock


def remove_data_dir(path: Path, attempts: int = 10, wait_s: float = 0.2) -> bool:
    """Delete the demo data. Windows can hold a closed SQLite file briefly, so retry."""
    for attempt in range(attempts):
        try:
            shutil.rmtree(path)
            return True
        except OSError as exc:
            if not path.exists():
                return True
            error = exc
            if attempt < attempts - 1:
                time.sleep(wait_s)
    print(f"Could not delete the demo data, please delete {path}\n  {error}", file=sys.stderr)
    return False


def print_instructions(port: int, scenario: str, keys: dict[str, str]) -> None:
    print(f"\nDashboard: http://{HOST}:{port}/dashboard/   (scenario: {scenario}, simulated data)")
    print("\nTEMPORARY keys, shown only once, useless after this demo stops:\n")
    for user, key in keys.items():
        print(f"  {user:6} {DEMO_USERS[user].value:17} {key}")
    print(
        "\nWalkthrough:\n"
        f"  1. Sign in with alice's key and open {DEMO_MACHINE}, the machine with the fault.\n"
        "  2. Under 'Ask the agent', click 'Get recommendation' and read the evidence.\n"
        "  3. Sign out, then sign in with carol's key. Alice cannot approve her own request.\n"
        "  4. Open 'Approvals' and approve the request as carol.\n"
        "  5. Open 'Audit trail' to see who asked, who approved, and that the chain is intact.\n"
    )
    if scenario == "healthy":
        print("Note: a healthy machine produces no approval request, so step 4 is empty.\n")
    print("Press Ctrl+C to stop and delete the demo data.", flush=True)


def serve(scenario: str, port: int, sock: socket.socket, data_dir: Path) -> None:
    settings = demo_settings(scenario, data_dir)
    if not settings.ai4i_path.exists():
        print(
            "AI4I dataset not found: the demo works, but without the failure-risk model.\n"
            "To add it: uv run python datasets/download_scripts/download_ai4i.py"
        )
    print("Preparing the demo...", flush=True)
    services = build_services(settings)
    try:
        registry, keys = create_demo_keys()
        config = uvicorn.Config(
            create_app(settings, services, registry, analysts={}),
            log_level="warning",  # keeps the instructions on screen
            timeout_graceful_shutdown=3,
        )
        print_instructions(port, scenario, keys)
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        services.store.close()


def port_number(text: str) -> int:
    port = int(text)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")
    return port


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start a clean SpindleSage demo")
    parser.add_argument("--scenario", default="spindle_overheat", choices=SCENARIOS)
    parser.add_argument("--port", type=port_number, default=8000)
    args = parser.parse_args(argv)

    os.chdir(REPO_ROOT)  # the datasets and manuals are found relative to the repo
    check_dashboard()
    # Stop like Ctrl+C does, so these signals also delete the demo data.
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.default_int_handler)

    with reserve_port(args.port) as sock:
        data_dir = Path(tempfile.mkdtemp(prefix="spindlesage-demo-"))
        removed = False
        try:
            serve(args.scenario, args.port, sock, data_dir)
        except KeyboardInterrupt:
            print("\nStopping the demo.")
        finally:
            removed = remove_data_dir(data_dir)
    if removed:
        print("Demo data deleted.")
    return 0 if removed else 1


if __name__ == "__main__":
    raise SystemExit(main())
