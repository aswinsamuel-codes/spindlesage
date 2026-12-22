"""Roles and permissions (role-based access control).

Separation of duties is deliberate: an admin runs the system but does not
approve maintenance actions, and the telemetry service account can only send
data. Nobody, including the agent, has a permission that controls a machine.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    INGEST = "ingest"
    TECHNICIAN = "technician"
    MAINTENANCE_LEAD = "maintenance_lead"
    ADMIN = "admin"


class Permission(StrEnum):
    READ = "read"
    INGEST_TELEMETRY = "ingest_telemetry"
    REQUEST_RECOMMENDATION = "request_recommendation"
    DECIDE_APPROVAL = "decide_approval"
    COMPLETE_ACTION = "complete_action"
    READ_AUDIT = "read_audit"
    MANAGE_ALERTS = "manage_alerts"  # retire a camera, test phone alerts


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset({Permission.READ}),
    Role.INGEST: frozenset({Permission.INGEST_TELEMETRY}),
    Role.TECHNICIAN: frozenset(
        {Permission.READ, Permission.REQUEST_RECOMMENDATION, Permission.COMPLETE_ACTION}
    ),
    Role.MAINTENANCE_LEAD: frozenset(
        {
            Permission.READ,
            Permission.REQUEST_RECOMMENDATION,
            Permission.DECIDE_APPROVAL,
            Permission.COMPLETE_ACTION,
            Permission.READ_AUDIT,
            Permission.MANAGE_ALERTS,
        }
    ),
    Role.ADMIN: frozenset({Permission.READ, Permission.INGEST_TELEMETRY, Permission.READ_AUDIT}),
}


# Roles a company sign-in (OIDC) group may map to. Machines keep API keys, so not ingest.
SSO_ROLES = (Role.VIEWER, Role.TECHNICIAN, Role.MAINTENANCE_LEAD, Role.ADMIN)
# Roles that keep API-key sign-in when it is turned off for people: machines and wall screens.
KEY_ONLY_ROLES = frozenset({Role.INGEST, Role.VIEWER})
# User IDs of company sign-ins are "sso:" plus the identity provider's stable subject (`sub`).
SSO_USER_PREFIX = "sso:"


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: Role
    machines: frozenset[str] | None = None  # which machines it may report for; None = any
    # How this request signed in: "key" (X-API-Key) or "sso" (company sign-in session).
    auth: str = field(default="key", compare=False)
    display_name: str | None = field(default=None, compare=False)

    def can(self, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[self.role]

    def may_report_for(self, machine_id: str) -> bool:
        return self.machines is None or machine_id in self.machines


SYSTEM = Principal("spindlesage-agent", Role.VIEWER)


class RoleConflictError(ValueError):
    """A person's groups map to roles that one person must not hold together."""


# Each role here can do everything the ones before it can, so the highest one wins.
_NESTED_ROLES = (Role.VIEWER, Role.TECHNICIAN, Role.MAINTENANCE_LEAD)


def role_for_groups(
    groups: Collection[str], role_groups: Iterable[tuple[str, Role]]
) -> tuple[Role | None, tuple[str, ...]]:
    """Map identity-provider groups to one SpindleSage role.

    Returns (role, the groups that matched). No match gives (None, ()): no access. Several
    matches give the highest of viewer < technician < maintenance_lead. Admin together with
    any other role raises RoleConflictError: an admin runs the system but must not approve
    maintenance (separation of duties), so the provider's groups need fixing.
    """
    member = set(groups)
    matched = [(group, role) for group, role in role_groups if group in member]
    roles = {role for _, role in matched}
    names = tuple(sorted(group for group, _ in matched))
    if not roles:
        return None, ()
    if Role.ADMIN in roles and len(roles) > 1:
        raise RoleConflictError("Groups map to admin and to another role")
    if roles - set(_NESTED_ROLES) - {Role.ADMIN}:
        raise RoleConflictError("Company sign-in cannot grant this role")
    if Role.ADMIN in roles:
        return Role.ADMIN, names
    return max(roles, key=_NESTED_ROLES.index), names
