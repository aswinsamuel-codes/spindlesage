"""Company sign-in pieces that need no PyJWT, and what happens without the `oidc` extra.

These run whether or not pyjwt[crypto] is installed. tests/test_oidc.py needs it.
"""

import builtins
import importlib.util
import sys

import pytest
from fastapi.testclient import TestClient

from apps.api.app import create_app
from apps.api.auth import ApiKeyRegistry
from apps.api.oidc import EXTRA_MISSING, OidcClient, OidcError, oidc_extra_missing
from apps.api.services import build_services
from apps.api.settings import Settings, parse_role_groups
from core.event_engine.roles import Role, RoleConflictError, role_for_groups

ROLE_GROUPS = (
    ("SS-Viewers", Role.VIEWER),
    ("SS-Techs", Role.TECHNICIAN),
    ("SS-Leads", Role.MAINTENANCE_LEAD),
    ("SS-Admins", Role.ADMIN),
)
OIDC = {
    "oidc_issuer": "https://idp.example.test",
    "oidc_client_id": "spindlesage",
    "oidc_client_secret": "s3cret-that-must-not-show",
    "oidc_redirect_url": "https://spindlesage.example.test/auth/callback",
    "oidc_role_groups": (("SS-Techs", Role.TECHNICIAN),),
}
HAVE_EXTRA = importlib.util.find_spec("jwt") is not None


@pytest.fixture
def without_pyjwt(monkeypatch):
    """Make `import jwt` fail, as in an environment synced without --extra oidc."""
    for name in [m for m in sys.modules if m == "jwt" or m.startswith("jwt.")]:
        monkeypatch.delitem(sys.modules, name)
    real_import = builtins.__import__

    def refuse(name, *args, **kwargs):
        if name == "jwt" or name.startswith("jwt."):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refuse)


# -- without the oidc extra ---------------------------------------------------------------


class TestWithoutTheExtra:
    def test_reported_missing(self, without_pyjwt):
        assert oidc_extra_missing() == EXTRA_MISSING
        assert "uv sync --extra oidc" in EXTRA_MISSING

    def test_turning_oidc_on_is_a_clear_configuration_error(self, without_pyjwt):
        with pytest.raises(ValueError) as error:
            Settings(**OIDC)
        assert str(error.value) == EXTRA_MISSING
        assert OIDC["oidc_client_secret"] not in str(error.value)

    def test_from_env_fails_at_start_up(self, without_pyjwt, monkeypatch):
        monkeypatch.setenv("SPINDLESAGE_OIDC_ISSUER", OIDC["oidc_issuer"])
        monkeypatch.setenv("SPINDLESAGE_OIDC_CLIENT_ID", "x")
        monkeypatch.setenv("SPINDLESAGE_OIDC_CLIENT_SECRET", "y")
        monkeypatch.setenv("SPINDLESAGE_OIDC_REDIRECT_URL", OIDC["oidc_redirect_url"])
        monkeypatch.setenv("SPINDLESAGE_OIDC_ROLE_GROUPS", "G=viewer")
        with pytest.raises(ValueError, match="uv sync --extra oidc"):
            Settings.from_env()

    def test_core_runs_with_oidc_off(self, without_pyjwt):
        settings = Settings(db_path=":memory:", ai4i_path=None, demo_scenario="healthy")
        app = create_app(settings, build_services(settings),
                         ApiKeyRegistry.from_plain_keys({"k": ("vera", Role.VIEWER)}))  # fmt: skip
        client = TestClient(app)
        assert client.get("/health").json()["company_sign_in"] == "off"
        assert client.get("/auth/config").json()["company_sign_in"] is False
        assert client.get("/me", headers={"X-API-Key": "k"}).json()["user_id"] == "vera"
        assert "jwt" not in sys.modules

    def test_the_client_refuses_tokens_rather_than_skipping_checks(self, without_pyjwt):
        client = OidcClient(issuer=OIDC["oidc_issuer"], client_id="c", client_secret="s",
                            redirect_url=OIDC["oidc_redirect_url"])  # fmt: skip
        with pytest.raises(OidcError) as error:
            client._check_id_token("a.b.c", "nonce")
        assert error.value.reason == "unavailable"

    @pytest.mark.skipif(not HAVE_EXTRA, reason="needs the oidc extra")
    def test_reported_present_when_installed(self):
        assert oidc_extra_missing() is None
        assert Settings(**OIDC).oidc_enabled


# -- role mapping ------------------------------------------------------------------------


class TestRoleMapping:
    def test_no_matching_group_means_no_access(self):
        assert role_for_groups(["Finance", "Everyone"], ROLE_GROUPS) == (None, ())
        assert role_for_groups([], ROLE_GROUPS) == (None, ())

    def test_single_group(self):
        assert role_for_groups(["SS-Techs", "Other"], ROLE_GROUPS) == (
            Role.TECHNICIAN,
            ("SS-Techs",),
        )

    def test_highest_nested_role_wins(self):
        role, matched = role_for_groups(["SS-Viewers", "SS-Leads", "SS-Techs"], ROLE_GROUPS)
        assert role is Role.MAINTENANCE_LEAD
        assert matched == ("SS-Leads", "SS-Techs", "SS-Viewers")

    def test_admin_alone(self):
        assert role_for_groups(["SS-Admins"], ROLE_GROUPS)[0] is Role.ADMIN

    @pytest.mark.parametrize("other", ["SS-Viewers", "SS-Techs", "SS-Leads"])
    def test_admin_with_another_role_is_refused(self, other):
        with pytest.raises(RoleConflictError):
            role_for_groups(["SS-Admins", other], ROLE_GROUPS)

    def test_ingest_cannot_be_granted(self):
        with pytest.raises(RoleConflictError):
            role_for_groups(["G"], [("G", Role.INGEST)])

    def test_group_names_are_exact(self):
        assert role_for_groups(["ss-techs", "SS-Techs "], ROLE_GROUPS) == (None, ())

    def test_parse_setting(self):
        assert parse_role_groups(" A=viewer, B=Technician ,C=d=maintenance_lead,") == (
            ("A", Role.VIEWER), ("B", Role.TECHNICIAN), ("C=d", Role.MAINTENANCE_LEAD),
        )  # fmt: skip
        for bad in ("A", "A=ingest", "A=boss", "=viewer", "A=viewer,A=admin"):
            with pytest.raises(ValueError):
                parse_role_groups(bad)
