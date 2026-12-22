"""Manage API keys.

    uv run python -m apps.api.keys add --user alice --role maintenance_lead
    uv run python -m apps.api.keys add --user camera-1 --role ingest --machine cnc-sim-01
    uv run python -m apps.api.keys link --user alice --sso-subject <sub from the provider>
    uv run python -m apps.api.keys list

The key is printed once and only its hash is stored. Keep it somewhere safe.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from apps.api.auth import ApiKeyRegistry
from apps.api.settings import Settings
from core.event_engine.roles import Role


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage SpindleSage API keys")
    parser.add_argument("--file", type=Path, default=Settings.from_env().api_keys_file)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="create or replace a user's key")
    add.add_argument("--user", required=True)
    add.add_argument("--role", required=True, choices=[r.value for r in Role])
    add.add_argument(
        "--machine",
        action="append",
        help="ingest keys only: the machine this key may report for (repeat for more)",
    )
    link = sub.add_parser(
        "link", help="link a person's key entry to their company sign-in (OIDC subject)"
    )
    link.add_argument("--user", required=True)
    group = link.add_mutually_exclusive_group(required=True)
    group.add_argument("--sso-subject", help="the stable `sub` the identity provider sends")
    group.add_argument("--remove", action="store_true", help="remove the link")
    sub.add_parser("list", help="list users and roles (never keys)")
    args = parser.parse_args(argv)
    if args.command == "add" and args.machine and args.role != Role.INGEST:
        parser.error("--machine only works with --role ingest")

    registry = ApiKeyRegistry.from_file(args.file)
    if args.command == "link":
        try:
            registry = registry.with_sso_subject(
                args.user, None if args.remove else args.sso_subject.strip()
            )
        except ValueError as exc:
            parser.error(str(exc))
        registry.save(args.file)
        print(f"{'Unlinked' if args.remove else 'Linked'} {args.user}'s company sign-in")
    elif args.command == "add":
        try:
            registry, key = registry.with_key(args.user, Role(args.role), args.machine)
        except ValueError as exc:
            parser.error(str(exc))
        registry.save(args.file)
        print(f"API key for {args.user} ({args.role}). It is shown only once:\n\n  {key}\n")
        print(f"Stored its hash in {args.file}")
    else:
        for user_id, role in registry.users():
            machines = registry.machines(user_id)
            only = "" if machines is None else f"  only {', '.join(sorted(machines))}"
            linked = "  linked to company sign-in" if registry.sso_subject(user_id) else ""
            print(f"{user_id:20} {role.value}{only}{linked}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
