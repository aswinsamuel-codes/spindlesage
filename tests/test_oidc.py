"""Company sign-in (OpenID Connect) tests, against a fake identity provider in this process.

No network: the provider answers through the HTTP function the app is given. It signs with
PyJWT and keys from `cryptography`. The whole module is skipped when the optional `oidc` extra
(pyjwt[crypto]) is not installed; tests/test_oidc_core.py covers that case.
"""

import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import time
from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

jwt = pytest.importorskip("jwt", reason="needs the oidc extra: uv sync --extra oidc")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from apps.api.app import _HideCallbackQuery, create_app  # noqa: E402
from apps.api.auth import ApiKeyEntry, ApiKeyRegistry, hash_key  # noqa: E402
from apps.api.keys import main as keys_main  # noqa: E402
from apps.api.oidc import OidcClient, OidcError, parse_jwks  # noqa: E402
from apps.api.security import FailedAuthThrottle  # noqa: E402
from apps.api.services import build_services  # noqa: E402
from apps.api.sessions import SessionStore, csrf_token_for  # noqa: E402
from apps.api.settings import Settings  # noqa: E402
from core.event_engine.approvals import ApprovalService  # noqa: E402
from core.event_engine.roles import Role  # noqa: E402
from core.event_engine.store import OperationsStore  # noqa: E402
from core.telemetry.buffer import TelemetryBuffer  # noqa: E402

ISSUER = "https://idp.example.test/realms/factory"
CLIENT_ID = "spindlesage"
CLIENT_SECRET = "s3cret-client-value-that-must-never-leak"
REDIRECT = "https://testserver/auth/callback"
ROLE_GROUPS = (
    ("SS-Viewers", Role.VIEWER),
    ("SS-Techs", Role.TECHNICIAN),
    ("SS-Leads", Role.MAINTENANCE_LEAD),
    ("SS-Admins", Role.ADMIN),
)
KEYS = {
    "k-wall": ("wall-1", Role.VIEWER),
    "k-ingest": ("gateway", Role.INGEST),
    "k-alice": ("alice", Role.TECHNICIAN),
    "k-carol": ("carol", Role.MAINTENANCE_LEAD),
    "k-dave": ("dave", Role.MAINTENANCE_LEAD),
}
SESSION_COOKIE = "__Host-spindlesage_session"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def int_b64(value: int) -> str:
    return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


_KEYS: dict[str, object] = {}


def rsa_key(name: str, bits: int = 2048) -> rsa.RSAPrivateKey:
    if name not in _KEYS:
        _KEYS[name] = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return _KEYS[name]


def ec_key(name: str, curve=ec.SECP256R1) -> ec.EllipticCurvePrivateKey:
    if name not in _KEYS:
        _KEYS[name] = ec.generate_private_key(curve())
    return _KEYS[name]


def public_jwk(key, kid: str, alg: str | None) -> dict:
    jwk = json.loads(jwt.algorithms.get_default_algorithms()[alg or "RS256"].to_jwk(
        key.public_key()))  # fmt: skip
    return jwk | {"kid": kid, "use": "sig"} | ({"alg": alg} if alg else {})


def unsigned_token(header: dict, claims: dict, signature: bytes = b"") -> str:
    head = b64url(json.dumps(header).encode())
    body = b64url(json.dumps(claims).encode())
    return f"{head}.{body}.{b64url(signature)}"


class FakeProvider:
    """A tiny OpenID Connect provider: discovery, JWKS, authorize and token endpoints."""

    def __init__(self):
        self.key, self.kid, self.alg = rsa_key("first"), "k1", "RS256"
        self.jwk_alg: str | None = "RS256"  # the "alg" the JWKS names; None leaves it out
        self.forge = None  # (header, claims) -> token, to send a token PyJWT would not make
        self.auth_methods = ["client_secret_basic", "client_secret_post"]
        self.person: dict = {}
        self.tamper: dict = {}  # claim changes applied when the next token is issued
        self.header: dict = {}
        self.sign_with = None  # another private key than the published one
        self._codes: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.token_requests: list[dict] = []
        self.discovery_status = 200  # set to an error to act like a provider that is down
        self.certs_status = 200

    def jwks(self) -> dict:
        return {"keys": [public_jwk(self.key, self.kid, self.jwk_alg)]}

    def authorize(self, url: str) -> tuple[str, str]:
        """What the browser does at the provider: sign in, come back with code and state."""
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == ISSUER + "/auth"
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert query["response_type"] == "code"
        assert query["client_id"] == CLIENT_ID
        assert query["redirect_uri"] == REDIRECT
        assert query["code_challenge_method"] == "S256"
        assert "openid" in query["scope"].split()
        code = f"code-{len(self._codes)}"
        self._codes[code] = query
        return code, query["state"]

    def sign(self, claims: dict, header: dict | None = None) -> str:
        header = {"typ": "JWT", "kid": self.kid} | (header or {})
        if self.forge:
            return self.forge(header, claims)
        return jwt.encode(claims, self.sign_with or self.key, algorithm=self.alg, headers=header)

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None):
        self.calls.append((method, url))
        if url == ISSUER + "/.well-known/openid-configuration":
            if self.discovery_status != 200:
                return self.discovery_status, b"down"
            return 200, json.dumps({
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/auth",
                "token_endpoint": ISSUER + "/token",
                "jwks_uri": ISSUER + "/certs",
                "token_endpoint_auth_methods_supported": self.auth_methods,
                "code_challenge_methods_supported": ["S256"],
            }).encode()  # fmt: skip
        if url == ISSUER + "/certs":
            if self.certs_status != 200:
                return self.certs_status, b"down"
            return 200, json.dumps(self.jwks()).encode()
        if url == ISSUER + "/token" and method == "POST":
            form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            self.token_requests.append({"headers": headers, "form": form})
            if "Authorization" in headers:
                user, _, password = (
                    base64.b64decode(headers["Authorization"][6:]).decode().partition(":")
                )
            else:
                user, password = form.get("client_id"), form.get("client_secret")
            if (user, password) != (CLIENT_ID, CLIENT_SECRET):
                return 401, b'{"error": "invalid_client"}'
            query = self._codes.pop(form.get("code"), None)
            if query is None or form.get("redirect_uri") != REDIRECT:
                return 400, b'{"error": "invalid_grant"}'
            challenge = b64url(hashlib.sha256(form["code_verifier"].encode()).digest())
            if challenge != query["code_challenge"]:
                return 400, b'{"error": "invalid_grant"}'
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                      "nonce": query["nonce"]} | self.person  # fmt: skip
            claims |= self.tamper
            claims = {k: v for k, v in claims.items() if v is not None}
            return 200, json.dumps({"id_token": self.sign(claims, self.header),
                                    "access_token": "at-never-kept", "token_type": "Bearer"}
                                   ).encode()  # fmt: skip
        return 404, b"{}"


# -- fixtures ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def base_services():
    return build_services(
        Settings(db_path=":memory:", ai4i_path=None, demo_scenario="spindle_overheat")
    )


@pytest.fixture
def services(base_services):
    store = OperationsStore(":memory:")
    buffer = TelemetryBuffer()
    for machine_id in base_services.buffer.machine_ids():
        buffer.load_frame(base_services.buffer.frame(machine_id))
    return replace(base_services, store=store, buffer=buffer,
                   approvals=ApprovalService(store, ttl=timedelta(hours=8)))  # fmt: skip


@pytest.fixture
def idp():
    return FakeProvider()


def oidc_settings(**changes) -> Settings:
    return Settings(
        db_path=":memory:", ai4i_path=None,
        oidc_issuer=ISSUER, oidc_client_id=CLIENT_ID, oidc_client_secret=CLIENT_SECRET,
        oidc_redirect_url=REDIRECT, oidc_role_groups=ROLE_GROUPS,
    ) if not changes else replace(oidc_settings(), **changes)  # fmt: skip


class WallClock:
    def __init__(self):
        self.now = time.time()

    def __call__(self):
        return self.now


@pytest.fixture
def wall():
    return WallClock()


def make_client(services, idp, wall=time.time, settings=None, keys=None) -> TestClient:
    registry = keys or ApiKeyRegistry.from_plain_keys(KEYS)
    app = create_app(settings or oidc_settings(), services, registry,
                     oidc_http=idp, wall_clock=wall)  # fmt: skip
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def client(services, idp, wall):
    return make_client(services, idp, wall)


def person(sub: str, groups=("SS-Techs",), name="Test Person", email="p@example.test") -> dict:
    return {"sub": sub, "groups": list(groups), "name": name, "email": email}


def sign_in(client: TestClient, idp: FakeProvider, who: dict):
    """Run the whole browser round trip and return the callback response."""
    idp.person = who
    start = client.get("/auth/login", follow_redirects=False)
    assert start.status_code == 303, start.text
    code, state = idp.authorize(start.headers["location"])
    return client.get(f"/auth/callback?{urlencode({'code': code, 'state': state})}",
                      follow_redirects=False)  # fmt: skip


def csrf(client: TestClient) -> dict:
    return {"X-CSRF-Token": client.get("/me").json()["csrf_token"]}


def recommend(client: TestClient, headers: dict) -> dict:
    response = client.post("/machines/cnc-sim-01/recommendations", headers=headers,
                           json={"mode": "full"})  # fmt: skip
    assert response.status_code == 201, response.text
    return response.json()


def audit(services, action: str) -> list[dict]:
    return [e for e in services.store.audit_events(None, 1000, 0, False) if e["action"] == action]


# -- settings --------------------------------------------------------------------------


class TestSettings:
    def test_off_by_default(self, monkeypatch):
        for name in ("ISSUER", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URL", "ROLE_GROUPS"):
            monkeypatch.delenv(f"SPINDLESAGE_OIDC_{name}", raising=False)
        monkeypatch.delenv("SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE", raising=False)
        settings = Settings.from_env()
        assert not settings.oidc_enabled
        assert settings.key_signin_for_people

    def test_from_env(self, monkeypatch):
        monkeypatch.setenv("SPINDLESAGE_OIDC_ISSUER", ISSUER)
        monkeypatch.setenv("SPINDLESAGE_OIDC_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("SPINDLESAGE_OIDC_CLIENT_SECRET", CLIENT_SECRET)
        monkeypatch.setenv("SPINDLESAGE_OIDC_REDIRECT_URL", REDIRECT)
        monkeypatch.setenv("SPINDLESAGE_OIDC_ROLE_GROUPS", "SS-Techs=technician")
        monkeypatch.setenv("SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE", "0")
        settings = Settings.from_env()
        assert settings.oidc_enabled and not settings.key_signin_for_people
        assert settings.oidc_role_groups == (("SS-Techs", Role.TECHNICIAN),)
        assert CLIENT_SECRET not in repr(settings)

    @pytest.mark.parametrize(
        "changes",
        [
            {"oidc_client_secret": None},
            {"oidc_client_id": None},
            {"oidc_redirect_url": None},
            {"oidc_role_groups": ()},
            {"oidc_issuer": "http://idp.example.test"},  # plain http off this computer
            {"oidc_redirect_url": "http://spindlesage.example.test/auth/callback"},
            {"oidc_redirect_url": "https://spindlesage.example.test/callback"},
            {"oidc_scopes": "profile email"},
            {"oidc_session_hours": 0},
            {"oidc_session_hours": 200},
        ],
    )
    def test_incomplete_or_unsafe_config_is_refused(self, changes):
        with pytest.raises(ValueError) as error:
            oidc_settings(**changes)
        assert CLIENT_SECRET not in str(error.value)

    def test_half_config_without_issuer_is_refused(self):
        with pytest.raises(ValueError, match="ISSUER"):
            Settings(oidc_client_id=CLIENT_ID)

    def test_people_keys_off_needs_company_sign_in(self):
        with pytest.raises(ValueError, match="KEY_SIGNIN_FOR_PEOPLE"):
            Settings(key_signin_for_people=False)

    def test_http_only_for_localhost_and_only_when_allowed(self):
        local = {
            "oidc_issuer": "http://localhost:8080/realms/test",
            "oidc_redirect_url": "http://localhost:8000/auth/callback",
        }
        assert oidc_settings(**local, oidc_allow_http_localhost=True).oidc_enabled
        with pytest.raises(ValueError, match="ALLOW_HTTP_LOCALHOST"):
            oidc_settings(**local)
        with pytest.raises(ValueError, match="https"):
            oidc_settings(oidc_issuer="http://idp.example.test/realms/x",
                          oidc_allow_http_localhost=True)  # fmt: skip

    def test_the_client_refuses_a_plain_http_issuer_unless_allowed(self):
        with pytest.raises(ValueError, match="https"):
            OidcClient(issuer="http://localhost:8080", client_id="c", client_secret="s",
                       redirect_url=REDIRECT)  # fmt: skip
        OidcClient(issuer="http://localhost:8080", client_id="c", client_secret="s",
                   redirect_url=REDIRECT, allow_http_localhost=True)  # fmt: skip


# -- OIDC off: everything as before ----------------------------------------------------


class TestOidcOff:
    @pytest.fixture
    def off(self, services, idp):
        return make_client(services, idp, settings=Settings(db_path=":memory:", ai4i_path=None))

    def test_auth_routes_absent_and_config_says_off(self, off, idp):
        assert off.get("/auth/config").json() == {
            "company_sign_in": False, "provider_name": None, "key_signin_for_people": True,
        }  # fmt: skip
        for path in ("/auth/login", "/auth/callback?code=x&state=y"):
            assert off.get(path, follow_redirects=False).status_code == 404
        assert off.post("/auth/logout").status_code in (404, 405)
        assert off.get("/health").json()["company_sign_in"] == "off"
        assert idp.calls == []  # never contacts a provider

    def test_keys_work_as_before_and_cookies_are_ignored(self, off):
        off.cookies.set(SESSION_COOKIE, "made-up")
        off.cookies.set("spindlesage_session", "made-up")
        missing = off.get("/me")
        assert missing.status_code == 401
        assert missing.json()["detail"] == "Missing or invalid API key"
        me = off.get("/me", headers={"X-API-Key": "k-alice"}).json()
        assert me["user_id"] == "alice" and me["auth"] == "key"
        assert "csrf_token" not in me
        # Writes with a key need no CSRF token, exactly as before.
        recommend(off, {"X-API-Key": "k-alice"})


# -- the sign-in round trip ------------------------------------------------------------


class TestSignIn:
    def test_success_sets_a_safe_cookie_and_no_tokens(self, client, idp, services):
        response = sign_in(client, idp, person("sub-123", name="Tess Tech"))
        assert response.status_code == 303
        assert response.headers["location"] == "/dashboard/"
        cookies = response.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(SESSION_COOKIE + "="))
        flags = {part.strip().lower() for part in session.split(";")[1:]}
        assert {"httponly", "secure", "samesite=strict", "path=/"} <= flags
        assert not any(f.startswith("domain") for f in flags)
        assert f"max-age={8 * 3600}" in flags
        # The login-binding cookie is cleared, and nothing of the provider's tokens is sent.
        assert any(c.startswith("__Host-spindlesage_login=") and "Max-Age=0" in c for c in cookies)
        assert "at-never-kept" not in response.text + "".join(cookies)
        assert "eyJ" not in "".join(cookies)

        me = client.get("/me").json()
        assert me["user_id"] == "sso:sub-123"
        assert me["role"] == "technician"
        assert me["auth"] == "sso" and me["display_name"] == "Tess Tech"
        assert len(me["csrf_token"]) >= 40 and me["session_expires_utc"]

        (event,) = audit(services, "session.signed_in")
        assert event["actor"] == "sso:sub-123" and event["actor_role"] == "technician"
        assert event["details"]["subject"] == "sub-123"
        assert event["details"]["email"] == "p@example.test"
        assert event["details"]["groups_matched"] == ["SS-Techs"]
        assert services.store.verify_audit_chain().ok

    def test_uses_pkce_and_keeps_the_secret_off_the_wire_to_the_browser(self, client, idp):
        start = client.get("/auth/login", follow_redirects=False)
        location = start.headers["location"]
        assert CLIENT_SECRET not in location and "code_challenge=" in location
        login_cookie = next(c for c in start.headers.get_list("set-cookie")
                            if c.startswith("__Host-spindlesage_login="))  # fmt: skip
        flags = {p.strip().lower() for p in login_cookie.split(";")[1:]}
        assert {"httponly", "secure", "samesite=lax", "path=/"} <= flags
        idp.person = person("sub-1")
        code, state = idp.authorize(location)
        client.get(f"/auth/callback?code={code}&state={state}", follow_redirects=False)
        (request,) = idp.token_requests
        assert request["form"]["code_verifier"]
        assert request["headers"]["Authorization"].startswith("Basic ")

    def test_client_secret_post_when_basic_is_not_offered(self, client, idp):
        idp.auth_methods = ["client_secret_post"]
        assert sign_in(client, idp, person("sub-1")).headers["location"] == "/dashboard/"
        (request,) = idp.token_requests
        assert "Authorization" not in request["headers"]
        assert request["form"]["client_secret"] == CLIENT_SECRET

    def test_no_group_means_no_access(self, client, idp, services):
        response = sign_in(client, idp, person("sub-9", groups=["Finance"]))
        assert response.headers["location"] == "/dashboard/#signin-error=no_access"
        assert SESSION_COOKIE not in response.headers.get("set-cookie", "").split("=")[0]
        assert client.get("/me").status_code == 401
        (event,) = audit(services, "session.sign_in_refused")
        assert event["details"]["reason"] == "no_access"

    def test_admin_plus_lead_is_refused(self, client, idp):
        response = sign_in(client, idp, person("sub-9", groups=["SS-Admins", "SS-Leads"]))
        assert response.headers["location"].endswith("#signin-error=role_conflict")
        assert client.get("/me").status_code == 401

    def test_cancelled_at_the_provider(self, client):
        response = client.get("/auth/callback?error=access_denied&state=x", follow_redirects=False)
        assert response.headers["location"].endswith("#signin-error=cancelled")

    def test_callback_from_another_browser_is_refused(self, client, idp, services):
        idp.person = person("sub-1")
        start = client.get("/auth/login", follow_redirects=False)
        code, state = idp.authorize(start.headers["location"])
        other = make_client(services, idp)  # no login-binding cookie: login CSRF
        response = other.get(f"/auth/callback?code={code}&state={state}", follow_redirects=False)
        assert response.headers["location"].endswith("#signin-error=expired")
        assert other.get("/me").status_code == 401

    def test_state_is_single_use(self, client, idp):
        idp.person = person("sub-1")
        start = client.get("/auth/login", follow_redirects=False)
        code, state = idp.authorize(start.headers["location"])
        client.get(f"/auth/callback?code={code}&state={state}", follow_redirects=False)
        again = client.get(f"/auth/callback?code={code}&state={state}", follow_redirects=False)
        assert again.headers["location"].endswith("#signin-error=expired")

    @pytest.mark.parametrize(
        "tamper",
        [
            {"aud": "another-app"},
            {"iss": "https://evil.example.test"},
            {"exp": 1_000_000},
            {"iat": int(time.time()) + 3600},
            {"nonce": "replayed"},
            {"sub": None},
            {"sub": ""},
            {"aud": [CLIENT_ID, "another-app"]},  # several audiences and no azp
        ],
    )
    def test_bad_id_tokens_are_refused(self, client, idp, tamper):
        idp.tamper = tamper
        response = sign_in(client, idp, person("sub-1"))
        assert response.headers["location"].endswith("#signin-error=failed")
        assert client.get("/me").status_code == 401

    def test_wrongly_signed_tokens_are_refused(self, client, idp):
        idp.sign_with = rsa_key("attacker")
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")
        assert client.get("/me").status_code == 401

    def test_key_rotation_fetches_new_keys(self, client, idp, wall):
        assert sign_in(client, idp, person("s")).headers["location"] == "/dashboard/"
        idp.key, idp.kid = rsa_key("second"), "k2"
        wall.now += 30  # keys are fetched again at most once a minute
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")
        wall.now += 31
        assert sign_in(client, idp, person("s")).headers["location"] == "/dashboard/"

    def test_wrong_client_secret_fails_without_leaking(self, services, idp, caplog):
        app_client = make_client(
            services, idp, settings=oidc_settings(oidc_client_secret="not-the-right-one")
        )
        with caplog.at_level(logging.DEBUG):
            response = sign_in(app_client, idp, person("s"))
        assert response.headers["location"].endswith("#signin-error=failed")
        # The server's own log lines (httpx logs the test browser's requests, not the server's).
        logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("spindle"))
        assert "not-the-right-one" not in logged
        assert "code-0" not in logged
        assert "invalid_client" in logged

    def test_provider_unreachable(self, services):
        def down(*_):
            raise OidcError("Could not reach the identity provider: URLError")

        response = make_client(services, down).get("/auth/login", follow_redirects=False)
        assert response.headers["location"].endswith("#signin-error=unavailable")

    def test_discovery_must_name_the_same_issuer(self, services, idp):
        def lying(method, url, headers, body):
            status, payload = idp(method, url, headers, body)
            if url.endswith("openid-configuration"):
                payload = json.dumps(json.loads(payload) | {"issuer": "https://evil.test"}).encode()
            return status, payload

        response = make_client(services, lying).get("/auth/login", follow_redirects=False)
        assert response.headers["location"].endswith("#signin-error=unavailable")

    def test_google_style_email_mapping_needs_a_verified_address(self, services, idp):
        settings = oidc_settings(
            oidc_groups_claim="email",
            oidc_role_groups=(("lee@example.test", Role.MAINTENANCE_LEAD),),
        )
        app_client = make_client(services, idp, settings=settings)
        who = {"sub": "g-1", "email": "lee@example.test", "email_verified": False}
        assert sign_in(app_client, idp, who).headers["location"].endswith("=no_access")
        who["email_verified"] = True
        assert sign_in(app_client, idp, who).headers["location"] == "/dashboard/"
        assert app_client.get("/me").json()["role"] == "maintenance_lead"

    def test_path_prefix_behind_a_proxy(self, services, idp):
        settings = oidc_settings(oidc_redirect_url="https://testserver/ss/auth/callback")
        app_client = make_client(services, idp, settings=settings)
        response = app_client.get("/auth/callback?error=x&state=y", follow_redirects=False)
        assert response.headers["location"] == "/ss/dashboard/#signin-error=cancelled"


# -- CSRF, lifetime, sign-out ----------------------------------------------------------


class TestSessions:
    def test_writes_need_the_csrf_token(self, client, idp):
        sign_in(client, idp, person("sub-t"))
        assert client.get("/machines").status_code == 200  # reads need none
        path, body = "/machines/cnc-sim-01/recommendations", {"mode": "full"}
        assert client.post(path, json=body).status_code == 403
        wrong = client.post(path, json=body, headers={"X-CSRF-Token": "guess"})
        assert wrong.status_code == 403 and "CSRF" in wrong.json()["detail"]
        assert client.post(path, json=body, headers=csrf(client)).status_code == 201

    def test_csrf_token_belongs_to_its_session(self, client, services, idp):
        sign_in(client, idp, person("sub-a"))
        other = make_client(services, idp)
        sign_in(other, idp, person("sub-b"))
        response = other.post("/machines/cnc-sim-01/recommendations", json={"mode": "full"},
                              headers=csrf(client))  # fmt: skip
        assert response.status_code == 403

    def test_session_ends_after_its_lifetime(self, client, idp, wall):
        sign_in(client, idp, person("sub-t"))
        wall.now += 8 * 3600 - 5
        assert client.get("/me").status_code == 200
        wall.now += 10
        response = client.get("/me")
        assert response.status_code == 401 and "sign in again" in response.json()["detail"]

    def test_sign_out(self, client, idp, services):
        sign_in(client, idp, person("sub-t"))
        token = csrf(client)
        assert client.post("/auth/logout").status_code == 403  # CSRF here too
        response = client.post("/auth/logout", headers=token)
        assert response.status_code == 200
        cleared = response.headers["set-cookie"]
        assert cleared.startswith(SESSION_COOKIE + "=") and "Max-Age=0" in cleared
        assert client.get("/me").status_code == 401
        assert len(audit(services, "session.signed_out")) == 1

    def test_signed_out_token_is_dead_even_if_replayed(self, client, idp):
        sign_in(client, idp, person("sub-t"))
        stolen = client.cookies.get(SESSION_COOKIE)
        client.post("/auth/logout", headers=csrf(client))
        client.cookies.set(SESSION_COOKIE, stolen)
        assert client.get("/me").status_code == 401

    def test_database_keeps_only_the_token_hash(self, tmp_path):
        store = OperationsStore(tmp_path / "s.db")
        sessions = SessionStore(store, 60)
        token, _ = sessions.create("u", Role.VIEWER, "s", "Una")
        (row,) = store._conn.execute("SELECT * FROM oidc_sessions").fetchall()
        assert row["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
        stored = " ".join(str(v) for v in tuple(row))
        assert token not in stored and csrf_token_for(token) not in stored
        assert (row["user_id"], row["role"], row["subject"]) == ("u", "viewer", "s")
        assert row["created_at"] < row["expires_at"]
        store.close()
        raw = (tmp_path / "s.db").read_bytes()
        assert token.encode() not in raw and csrf_token_for(token).encode() not in raw
        sessions = SessionStore(OperationsStore(tmp_path / "s.db"), 60)
        assert sessions.get(token).user_id == "u"
        assert sessions.get("other") is None and sessions.end(token) and sessions.get(token) is None

    def test_expired_sessions_are_cleaned_up(self, tmp_path):
        clock = WallClock()
        sessions = SessionStore(OperationsStore(":memory:"), 60, clock)
        old, _ = sessions.create("old", Role.VIEWER, "a", None)
        clock.now += 30
        sessions.create("new", Role.VIEWER, "b", None)
        clock.now += 31
        assert sessions.delete_expired() == 1 and len(sessions) == 1
        assert sessions.get(old) is None
        clock.now += 60
        assert len(sessions) == 0

    def test_session_survives_an_app_restart(self, tmp_path, base_services, idp):
        path = tmp_path / "spindlesage.db"

        def start():
            store = OperationsStore(path)
            return store, make_client(replace(base_services, store=store,
                                              approvals=ApprovalService(store)), idp)  # fmt: skip

        store, first = start()
        sign_in(first, idp, person("sub-r", groups=["SS-Leads"], name="Rae"))
        cookie, token = first.cookies.get(SESSION_COOKIE), csrf(first)
        store.close()

        store, second = start()  # a new process: nothing in memory survives
        second.cookies.set(SESSION_COOKIE, cookie)
        with second:  # runs start-up, which cleans out ended sessions only
            me = second.get("/me").json()
            assert me["user_id"] == "sso:sub-r" and me["display_name"] == "Rae"
            assert me["role"] == "maintenance_lead"
            assert me["csrf_token"] == token["X-CSRF-Token"]
            assert recommend(second, token)["approvals"]
            assert second.post("/auth/logout", headers=token).status_code == 200
        store.close()
        store, third = start()
        third.cookies.set(SESSION_COOKIE, cookie)
        assert third.get("/me").status_code == 401  # signed out for good
        store.close()

    def test_ended_sessions_are_removed_at_start_up(self, tmp_path, base_services, idp, wall):
        path = tmp_path / "spindlesage.db"
        store = OperationsStore(path)
        services = replace(base_services, store=store, approvals=ApprovalService(store))
        sign_in(make_client(services, idp, wall), idp, person("sub-e"))
        wall.now += 9 * 3600
        assert store._conn.execute("SELECT COUNT(*) FROM oidc_sessions").fetchone()[0] == 1
        with make_client(services, idp, wall):  # start-up
            count = store._conn.execute("SELECT COUNT(*) FROM oidc_sessions").fetchone()[0]
        assert count == 0

    def test_session_probe_never_counts_as_a_failed_sign_in(self, services, idp):
        throttle = FailedAuthThrottle(limit=2)
        app = create_app(oidc_settings(), services, ApiKeyRegistry.from_plain_keys(KEYS),
                         throttle=throttle, oidc_http=idp)  # fmt: skip
        browser = TestClient(app, base_url="https://testserver")
        for _ in range(5):
            assert browser.get("/auth/session").json() == {"signed_in": False}
        sign_in(browser, idp, person("sub-t"))
        assert browser.get("/auth/session").json() == {"signed_in": True}

    def test_api_key_wins_over_the_cookie(self, client, idp):
        sign_in(client, idp, person("sub-t"))
        me = client.get("/me", headers={"X-API-Key": "k-carol"}).json()
        assert me["user_id"] == "carol" and me["auth"] == "key"


# -- the four-eyes rule across key and company sign-in ---------------------------------


class TestFourEyes:
    @pytest.fixture
    def linked(self, services, idp, wall):
        registry = ApiKeyRegistry.from_plain_keys(KEYS).with_sso_subject("carol", "sub-carol")
        return lambda: make_client(services, idp, wall, keys=registry)

    def test_linked_person_cannot_approve_own_request_by_switching(self, linked, idp, services):
        browser = linked()
        approval = recommend(browser, {"X-API-Key": "k-carol"})["approvals"][0]["id"]
        sign_in(browser, idp, person("sub-carol", groups=["SS-Leads"], name="Carol"))
        assert browser.get("/me").json()["user_id"] == "carol"
        own = browser.post(f"/approvals/{approval}/approve", headers=csrf(browser))
        assert own.status_code == 403 and "Four-eyes" in own.json()["detail"]

        dave = browser.post(f"/approvals/{approval}/approve", headers={"X-API-Key": "k-dave"})
        assert dave.json()["status"] == "approved"

    def test_and_the_other_way_round(self, linked, idp):
        browser = linked()
        sign_in(browser, idp, person("sub-carol", groups=["SS-Leads"]))
        me = browser.get("/me").json()
        assert (me["user_id"], me["auth"]) == ("carol", "sso")
        request = recommend(browser, csrf(browser))["approvals"][0]
        assert request["requested_by"] == "carol"
        own = browser.post(f"/approvals/{request['id']}/approve", headers={"X-API-Key": "k-carol"})
        assert own.status_code == 403 and "Four-eyes" in own.json()["detail"]

        # The refusal is the four-eyes rule, not something else: another lead's key works.
        dave = browser.post(f"/approvals/{request['id']}/approve", headers={"X-API-Key": "k-dave"})
        assert dave.json()["status"] == "approved" and dave.json()["decided_by"] == "dave"

    def test_matched_on_subject_not_name_or_email(self, client, idp, services):
        sign_in(client, idp, person("sub-x", groups=["SS-Leads"], name="A", email="a@x.test"))
        approval = recommend(client, csrf(client))["approvals"][0]["id"]
        again = make_client(services, idp)
        sign_in(again, idp, person("sub-x", groups=["SS-Leads"], name="B", email="b@x.test"))
        assert again.post(f"/approvals/{approval}/approve", headers=csrf(again)).status_code == 403

        same_name = make_client(services, idp)
        sign_in(same_name, idp, person("sub-y", groups=["SS-Leads"], name="A", email="a@x.test"))
        decided = same_name.post(f"/approvals/{approval}/approve", headers=csrf(same_name))
        assert decided.json()["status"] == "approved"
        assert decided.json()["decided_by"] == "sso:sub-y"

    def test_a_key_cannot_pose_as_a_company_sign_in(self):
        with pytest.raises(ValueError, match="reserved"):
            ApiKeyEntry(hash_key("k"), "sso:sub-x", Role.MAINTENANCE_LEAD)

    def test_a_subject_links_to_one_user_and_never_to_a_machine(self):
        registry = ApiKeyRegistry.from_plain_keys(KEYS).with_sso_subject("carol", "s")
        with pytest.raises(ValueError):
            registry.with_sso_subject("dave", "s")
        with pytest.raises(ValueError):
            registry.with_sso_subject("gateway", "t")
        with pytest.raises(ValueError):
            registry.with_sso_subject("nobody", "t")

    def test_link_survives_save_load_and_new_key(self, tmp_path, capsys):
        path = tmp_path / "keys.json"
        keys_main(["--file", str(path), "add", "--user", "carol", "--role", "maintenance_lead"])
        keys_main(["--file", str(path), "link", "--user", "carol", "--sso-subject", "sub-c"])
        keys_main(["--file", str(path), "add", "--user", "carol", "--role", "maintenance_lead"])
        registry = ApiKeyRegistry.from_file(path)
        assert registry.user_for_sso_subject("sub-c") == "carol"
        keys_main(["--file", str(path), "list"])
        assert "linked to company sign-in" in capsys.readouterr().out
        keys_main(["--file", str(path), "link", "--user", "carol", "--remove"])
        assert ApiKeyRegistry.from_file(path).user_for_sso_subject("sub-c") is None


# -- turning key sign-in off for people ------------------------------------------------


class TestPeopleKeysOff:
    @pytest.fixture
    def strict(self, services, idp):
        return make_client(services, idp, settings=oidc_settings(key_signin_for_people=False))

    def test_only_machine_and_wall_screen_keys_work(self, strict):
        assert strict.get("/auth/config").json()["key_signin_for_people"] is False
        for key in ("k-alice", "k-carol"):
            response = strict.get("/me", headers={"X-API-Key": key})
            assert response.status_code == 401 and "company account" in response.json()["detail"]
            # Writes too, not only reads.
            write = strict.post("/machines/cnc-sim-01/recommendations",
                                headers={"X-API-Key": key}, json={"mode": "full"})  # fmt: skip
            assert write.status_code == 401
        assert strict.get("/me", headers={"X-API-Key": "k-wall"}).json()["role"] == "viewer"
        ingest = strict.post("/machines/cnc-sim-01/camera", headers={"X-API-Key": "k-ingest"},
                             json={"state": "clear"})  # fmt: skip
        assert ingest.status_code == 200

    def test_admin_and_linked_people_keys_are_off_too(self, services, idp):
        registry = ApiKeyRegistry(
            [
                ApiKeyEntry(hash_key("k-admin"), "root", Role.ADMIN),
                ApiKeyEntry(hash_key("k-carol"), "carol", Role.MAINTENANCE_LEAD, None, "sub-c"),
                ApiKeyEntry(hash_key("k-wall"), "wall-1", Role.VIEWER),
            ]
        )
        strict = make_client(services, idp, keys=registry,
                             settings=oidc_settings(key_signin_for_people=False))  # fmt: skip
        for key in ("k-admin", "k-carol"):
            assert strict.get("/me", headers={"X-API-Key": key}).status_code == 401
        assert strict.get("/me", headers={"X-API-Key": "k-wall"}).status_code == 200
        # The linked person still gets in, through the company, as the same user.
        sign_in(strict, idp, person("sub-c", groups=["SS-Leads"]))
        assert strict.get("/me").json()["user_id"] == "carol"

    def test_people_sign_in_through_the_company(self, strict, idp):
        sign_in(strict, idp, person("sub-l", groups=["SS-Leads"]))
        assert strict.get("/me").json()["role"] == "maintenance_lead"


# -- pieces ------------------------------------------------------------------------------


class TestPieces:
    def test_client_repr_hides_the_secret(self):
        client = OidcClient(issuer=ISSUER, client_id=CLIENT_ID, client_secret=CLIENT_SECRET,
                            redirect_url=REDIRECT)  # fmt: skip
        assert CLIENT_SECRET not in repr(client)

    def test_access_log_hides_the_callback_query(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                   ("1.2.3.4", "GET", "/auth/callback?code=abc&state=def", "1.1",
                                    303), None)  # fmt: skip
        assert _HideCallbackQuery().filter(record)
        assert "abc" not in record.getMessage() and "/auth/callback?[hidden]" in record.getMessage()


# -- algorithms: only asymmetric ones, strictly -------------------------------------------


def _now_claims(**extra) -> dict:
    now = int(time.time())
    return {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300} | extra


class TestAlgorithms:
    def test_none_is_refused(self, client, idp, caplog):
        idp.forge = lambda header, claims: unsigned_token(header | {"alg": "none"}, claims)
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")
        assert "Unsupported ID token algorithm none" in caplog.text
        assert client.get("/me").status_code == 401

    @pytest.mark.parametrize("alg", ["HS256", "HS384", "HS512"])
    def test_hmac_with_the_public_key_is_refused(self, client, idp, alg, caplog):
        """The classic confusion attack: sign with HMAC, using the published key as secret."""
        public_pem = idp.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        digest = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}[alg]

        def forge(header, claims):
            unsigned = unsigned_token(header | {"alg": alg}, claims).rsplit(".", 1)[0]
            signature = hmac.new(public_pem, unsigned.encode(), digest).digest()
            return f"{unsigned}.{b64url(signature)}"

        idp.forge = forge
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")
        assert f"Unsupported ID token algorithm {alg}" in caplog.text

    def test_hmac_keys_in_the_jwks_are_ignored(self):
        oct_key = {"kty": "oct", "kid": "h", "k": b64url(b"0" * 32), "alg": "HS256"}
        assert parse_jwks({"keys": [oct_key]}) == []

    @pytest.mark.parametrize("alg", ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512"])
    def test_rsa_family_is_accepted(self, client, idp, alg):
        idp.alg, idp.jwk_alg = alg, None
        assert sign_in(client, idp, person("s")).headers["location"] == "/dashboard/"

    @pytest.mark.parametrize(
        ("alg", "curve"),
        [("ES256", ec.SECP256R1), ("ES384", ec.SECP384R1), ("ES512", ec.SECP521R1)],
    )
    def test_elliptic_curves_are_accepted(self, client, idp, alg, curve):
        idp.key, idp.alg, idp.jwk_alg = ec_key(alg, curve), alg, alg
        assert sign_in(client, idp, person("s")).headers["location"] == "/dashboard/"

    def test_algorithm_must_suit_the_key(self, client, idp):
        # The JWKS holds an RSA key; a token claiming ES256 must not be checked against it.
        idp.sign_with, idp.alg = ec_key("ES256"), "ES256"
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")

    def test_algorithm_must_match_the_jwk_alg(self, client, idp):
        idp.alg = "RS512"  # the JWKS says RS256 for this key
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")

    @pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")  # the fake signer
    def test_short_rsa_keys_are_refused(self, client, idp):
        idp.key = rsa_key("short", bits=1024)
        assert parse_jwks(idp.jwks()) == []
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")

    @pytest.mark.parametrize(
        "tamper",
        [{"nbf": int(time.time()) + 3600}, {"exp": None}, {"iat": None}, {"iss": None},
         {"aud": None}, {"iat": "yesterday"}],
    )  # fmt: skip
    def test_time_and_required_claims(self, client, idp, tamper):
        idp.tamper = tamper
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")

    def test_nbf_in_the_past_is_fine(self, client, idp):
        idp.tamper = {"nbf": int(time.time()) - 60}
        assert sign_in(client, idp, person("s")).headers["location"] == "/dashboard/"

    def test_payload_cannot_be_changed_after_signing(self, client, idp):
        def forge(header, claims):
            good = jwt.encode(claims, idp.key, algorithm="RS256", headers=header)
            head, _, signature = good.split(".")
            evil = b64url(json.dumps(claims | {"sub": "someone-else"}).encode())
            return f"{head}.{evil}.{signature}"

        idp.forge = forge
        assert sign_in(client, idp, person("s")).headers["location"].endswith("=failed")


# -- what the database holds -----------------------------------------------


def test_sessions_table_holds_no_tokens_after_sign_in(tmp_path, base_services, idp):
    path = tmp_path / "db.sqlite"
    store = OperationsStore(path)
    services = replace(base_services, store=store, approvals=ApprovalService(store))
    browser = make_client(services, idp)
    sign_in(browser, idp, person("sub-z"))
    cookie = browser.cookies.get(SESSION_COOKIE)
    store.close()
    conn = sqlite3.connect(path)
    dump = "\n".join(conn.iterdump())
    conn.close()
    assert cookie not in dump and csrf_token_for(cookie) not in dump
    assert hashlib.sha256(cookie.encode()).hexdigest() in dump


# -- audit fixes: broken providers, public sign-in start, strict settings ---------------


def failed_with(response) -> str:
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert "#signin-error=" in location
    return location.split("#signin-error=", 1)[1]


class TestBrokenProvider:
    @pytest.mark.parametrize("document", [{"keys": 5}, {"keys": "x"}, {"keys": None}, [], 7])
    def test_a_malformed_key_set_is_a_failed_sign_in_not_a_crash(self, client, idp, document):
        idp.jwks = lambda: document
        assert failed_with(sign_in(client, idp, person("sub-bad-jwks"))) == "failed"

    def test_a_non_json_key_set_is_a_failed_sign_in(self, services, idp):
        def broken(method, url, headers, body):
            if url == ISSUER + "/certs":
                return 200, b"<html>"
            return idp(method, url, headers, body)

        app_client = make_client(services, broken)
        assert failed_with(sign_in(app_client, idp, person("sub-html-jwks"))) == "failed"

    def test_odd_auth_methods_fall_back_to_basic(self, client, idp):
        idp.auth_methods = 5  # not a list
        assert (
            sign_in(client, idp, person("sub-odd-methods"))
            .headers["location"]
            .endswith("/dashboard/")
        )
        assert "Authorization" in idp.token_requests[-1]["headers"]

    def test_an_unreachable_key_set_is_fetched_at_most_once_a_minute(self, services, idp, wall):
        client = make_client(services, idp, wall)
        idp.certs_status = 503
        assert failed_with(sign_in(client, idp, person("sub-a"))) == "failed"
        idp.certs_status = 200
        assert failed_with(sign_in(client, idp, person("sub-a"))) == "failed"
        assert sum(url.endswith("/certs") for _, url in idp.calls) == 1
        wall.now += 61
        assert sign_in(client, idp, person("sub-a")).headers["location"].endswith("/dashboard/")
        assert sum(url.endswith("/certs") for _, url in idp.calls) == 2

    def test_an_unreachable_provider_is_asked_again_only_after_a_pause(self, services, idp, wall):
        client = make_client(services, idp, wall)
        idp.discovery_status = 503
        assert failed_with(client.get("/auth/login", follow_redirects=False)) == "unavailable"
        idp.discovery_status = 200
        assert failed_with(client.get("/auth/login", follow_redirects=False)) == "unavailable"
        assert sum(url.endswith("openid-configuration") for _, url in idp.calls) == 1
        wall.now += 31
        assert (
            client.get("/auth/login", follow_redirects=False)
            .headers["location"]
            .startswith(ISSUER + "/auth?")
        )

    def test_a_broken_connection_is_a_provider_error(self, monkeypatch):
        import http.client

        from apps.api import oidc as oidc_module

        def boom(*_args, **_kwargs):
            raise http.client.IncompleteRead(b"")

        monkeypatch.setattr(oidc_module.urllib.request, "urlopen", boom)
        with pytest.raises(OidcError, match="Could not reach"):
            oidc_module.urllib_http("GET", ISSUER + "/certs", {}, None)


class TestPublicSignInStart:
    def test_one_address_cannot_fill_every_sign_in_slot(self, client, idp):
        from apps.api.app import LOGIN_STARTS_PER_MINUTE

        for _ in range(LOGIN_STARTS_PER_MINUTE):
            assert (
                client.get("/auth/login", follow_redirects=False)
                .headers["location"]
                .startswith(ISSUER + "/auth?")
            )
        assert failed_with(client.get("/auth/login", follow_redirects=False)) == "busy"
        oidc_client = next(
            c.cell_contents
            for route in client.app.routes
            if getattr(route, "path", "") == "/auth/login"
            for c in route.endpoint.__closure__ or ()
            if isinstance(c.cell_contents, OidcClient)
        )
        assert len(oidc_client._pending) == LOGIN_STARTS_PER_MINUTE


class TestStrictSwitches:
    @pytest.mark.parametrize("value", ["maybe", "2", "nope"])
    def test_an_unclear_switch_is_refused(self, monkeypatch, value):
        monkeypatch.setenv("SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE", value)
        with pytest.raises(ValueError, match="KEY_SIGNIN_FOR_PEOPLE must be 1 or 0"):
            Settings.from_env()

    @pytest.mark.parametrize("value", ["off", "No", "FALSE", "0"])
    def test_every_spelling_of_off_turns_people_keys_off(self, monkeypatch, value):
        monkeypatch.setenv("SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE", value)
        # Off needs company sign-in, so this error proves "off" was read as off.
        with pytest.raises(ValueError, match="needs company sign-in"):
            Settings.from_env()

    def test_session_hours_must_be_a_number(self, monkeypatch):
        monkeypatch.setenv("SPINDLESAGE_OIDC_SESSION_HOURS", "eight")
        with pytest.raises(ValueError, match="SESSION_HOURS must be a number of hours"):
            Settings.from_env()
