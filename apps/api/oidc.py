"""Company sign-in for people through OpenID Connect (Entra ID, Okta, Google, Keycloak, ...).

Authorization-code flow with PKCE, run entirely on the server:

1. /auth/login makes a random state, nonce and PKCE verifier, remembers them here, binds them
   to the browser with a short-lived cookie, and sends the browser to the provider.
2. /auth/callback takes the one-time code, exchanges it for tokens at the provider's token
   endpoint (with the client secret and the PKCE verifier), checks the ID token, and keeps only
   the identity it proves. The browser never sees an ID or access token; it gets a session
   cookie (apps/api/sessions.py).

ID tokens are checked with PyJWT (`pyjwt[crypto]`, the optional `oidc` extra: install it with
`uv sync --extra oidc`). It is imported only when company sign-in is on, so the rest of
SpindleSage runs without it. Only asymmetric algorithms are accepted (ALLOWED_ALGORITHMS); `none`
and HMAC (HS*) are refused before PyJWT sees the token, so a public JWKS key can never be used
as an HMAC secret. Signature, `iss`, `aud` (and `azp`), `exp`, `iat`, `nbf` and the nonce are
all checked.

Nothing secret is ever logged: not the client secret, the code, the tokens, state or nonce.

Status: experimental. So far this has been tested only against a local stand-in identity
provider, not yet against a real Entra ID, Okta, Google or Keycloak tenant.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

log = logging.getLogger("spindlesage.oidc")

# (method, url, headers, body) -> (status, body). Tests pass a fake identity provider.
HttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]

HTTP_TIMEOUT_S = 10
MAX_RESPONSE_BYTES = 1024 * 1024
PENDING_LOGIN_S = 600  # time allowed at the provider's sign-in page
MAX_PENDING_LOGINS = 2000
CLOCK_LEEWAY_S = 120
JWKS_REFRESH_MIN_S = 60  # at most one key-set fetch a minute, also after a failed one
DISCOVERY_RETRY_S = 30  # after a failed discovery fetch, wait before asking again
MIN_RSA_BITS = 2048
# Asymmetric only. Never "none", never HS256/384/512.
ALLOWED_ALGORITHMS = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512",
)  # fmt: skip
EXTRA_MISSING = (
    "Company sign-in (SPINDLESAGE_OIDC_ISSUER) needs the oidc extra, which is not installed. "
    "Install it with: uv sync --extra oidc"
)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class OidcError(Exception):
    """A sign-in failed. `reason` is a short code safe to show; the message is for logs."""

    def __init__(self, message: str, reason: str = "failed"):
        super().__init__(message)
        self.reason = reason


def oidc_extra_missing() -> str | None:
    """None when pyjwt[crypto] is installed, else the message saying how to install it."""
    try:
        from jwt.algorithms import has_crypto
    except ImportError:
        return EXTRA_MISSING
    return None if has_crypto else EXTRA_MISSING


def _jwt() -> Any:
    if oidc_extra_missing():
        raise OidcError(EXTRA_MISSING, "unavailable")
    import jwt

    return jwt


def urllib_http(method: str, url: str, headers: dict[str, str], body: bytes | None):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:  # noqa: S310
            return response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError,
            ValueError) as exc:  # fmt: skip
        raise OidcError(f"Could not reach the identity provider: {type(exc).__name__}") from None


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pkce_challenge(verifier: str) -> str:
    return b64url(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True)
class SigningKey:
    kid: str | None
    algorithm: str | None  # the JWK's own "alg", if it names one
    key: Any  # a cryptography public key


def parse_jwks(document: dict) -> list[SigningKey]:
    """The usable signing keys of a JWKS document; others are skipped."""
    jwt = _jwt()
    keys = []
    listed = document.get("keys") if isinstance(document, dict) else None
    for jwk in listed if isinstance(listed, list) else []:
        if not isinstance(jwk, dict) or jwk.get("use", "sig") != "sig":
            continue
        if jwk.get("kty") not in ("RSA", "EC"):  # never "oct": a shared secret
            continue
        alg = jwk.get("alg")
        if alg is not None and alg not in ALLOWED_ALGORITHMS:
            continue
        try:
            key = jwt.PyJWK.from_dict(jwk).key
        except (jwt.exceptions.PyJWKError, jwt.exceptions.InvalidKeyError, ValueError, TypeError):
            continue
        if jwk["kty"] == "RSA" and key.key_size < MIN_RSA_BITS:
            continue
        kid = jwk.get("kid")
        keys.append(SigningKey(kid if isinstance(kid, str) else None, alg, key))
    return keys


@dataclass(frozen=True)
class Identity:
    """What a checked ID token proves about the person. No tokens are kept."""

    subject: str
    groups: tuple[str, ...]
    name: str | None
    email: str | None


@dataclass(frozen=True)
class ProviderMetadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    auth_methods: tuple[str, ...]


@dataclass
class _Pending:
    verifier: str
    nonce: str
    browser_sha256: str
    created: float


def _allowed_url(url: object, allow_http_local: bool) -> bool:
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    if parts.scheme == "https":
        return bool(parts.hostname)
    return allow_http_local and parts.scheme == "http" and parts.hostname in LOCAL_HOSTS


class OidcClient:
    def __init__(
        self,
        *,
        issuer: str,
        client_id: str,
        client_secret: str,
        redirect_url: str,
        scopes: str = "openid profile email",
        groups_claim: str = "groups",
        http: HttpFn = urllib_http,
        clock: Callable[[], float] = time.time,
        allow_http_localhost: bool = False,
    ):
        # Plain http only for a provider on this computer, and only when asked for (testing).
        if not _allowed_url(issuer, allow_http_localhost):
            raise ValueError("The issuer must be an https URL")
        self.issuer = issuer
        self.client_id = client_id
        self._client_secret = client_secret
        self.redirect_url = redirect_url
        self.scopes = scopes
        self.groups_claim = groups_claim
        self.http = http
        self.clock = clock
        self._allow_http = allow_http_localhost
        self._metadata: ProviderMetadata | None = None
        self._metadata_failed = float("-inf")
        self._keys: list[SigningKey] = []
        self._keys_fetched = float("-inf")
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()  # one provider fetch at a time

    def __repr__(self) -> str:  # never the secret
        return f"OidcClient(issuer={self.issuer!r}, client_id={self.client_id!r})"

    # -- provider documents -------------------------------------------------------------

    def _get_json(self, url: str) -> dict:
        status, body = self.http("GET", url, {"Accept": "application/json"}, None)
        if status != 200 or len(body) > MAX_RESPONSE_BYTES:
            raise OidcError(f"The identity provider answered {status} for {urlsplit(url).path}")
        try:
            data = json.loads(body)
        except ValueError:
            raise OidcError("The identity provider sent something that is not JSON") from None
        if not isinstance(data, dict):
            raise OidcError("The identity provider sent an unexpected document")
        return data

    def metadata(self) -> ProviderMetadata:
        with self._fetch_lock:
            if self._metadata is not None:
                return self._metadata
            if self.clock() - self._metadata_failed < DISCOVERY_RETRY_S:
                # Sign-in pages are public: do not let them hammer a provider that is down.
                raise OidcError("The identity provider was unreachable moments ago")
            try:
                self._metadata = self._discover()
            except OidcError:
                self._metadata_failed = self.clock()
                raise
            return self._metadata

    def _discover(self) -> ProviderMetadata:
        doc = self._get_json(self.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if doc.get("issuer") != self.issuer:
            # Exactly as published: the same value must be in every ID token.
            raise OidcError("The provider's discovery document names another issuer")
        endpoints = [doc.get(k) for k in ("authorization_endpoint", "token_endpoint", "jwks_uri")]
        if not all(_allowed_url(u, self._allow_http) for u in endpoints):
            raise OidcError("The provider's endpoints must be https URLs")
        methods = doc.get("token_endpoint_auth_methods_supported")
        if not isinstance(methods, list) or not methods:
            methods = ["client_secret_basic"]
        return ProviderMetadata(*endpoints, tuple(m for m in methods if isinstance(m, str)))

    def _signing_keys(self, kid: str | None) -> list[SigningKey]:
        def matching() -> list[SigningKey]:
            return [k for k in self._keys if kid is None or k.kid in (kid, None)]

        found = matching()
        if found:
            return found
        jwks_uri = self.metadata().jwks_uri
        with self._fetch_lock:
            found = matching()  # another request may have just fetched them
            now = self.clock()
            if not found and now - self._keys_fetched >= JWKS_REFRESH_MIN_S:
                # Providers rotate keys; fetch again when a token names one we do not have.
                # The attempt counts even if it fails, so a provider that is down or sends
                # a broken key set is asked at most once a minute.
                self._keys_fetched = now
                self._keys = parse_jwks(self._get_json(jwks_uri))
                found = matching()
        return found

    # -- the flow ----------------------------------------------------------------------

    def start(self) -> tuple[str, str]:
        """Return the provider's sign-in URL and the token for the browser-binding cookie."""
        meta = self.metadata()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, browser = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            for key in [k for k, p in self._pending.items() if now - p.created > PENDING_LOGIN_S]:
                del self._pending[key]
            if len(self._pending) >= MAX_PENDING_LOGINS:
                raise OidcError("Too many sign-ins in progress; try again shortly", "busy")
            self._pending[state] = _Pending(verifier, nonce, _sha256(browser), now)
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_url,
                "scope": self.scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": pkce_challenge(verifier),
                "code_challenge_method": "S256",
            },
            quote_via=quote,
        )
        separator = "&" if "?" in meta.authorization_endpoint else "?"
        return f"{meta.authorization_endpoint}{separator}{query}", browser

    def finish(self, state: str, code: str, browser: str | None) -> Identity:
        """Check the callback, redeem the code and return the person it proves."""
        with self._lock:
            pending = self._pending.pop(state, None)  # one use only
        if pending is None or self.clock() - pending.created > PENDING_LOGIN_S:
            raise OidcError("Unknown or expired sign-in state", "expired")
        if not browser or not hmac.compare_digest(_sha256(browser), pending.browser_sha256):
            # Another browser's callback: a login-CSRF attempt or a lost cookie.
            raise OidcError("The sign-in was started in another browser", "expired")
        id_token = self._redeem(code, pending.verifier)
        return self._check_id_token(id_token, pending.nonce)

    def _redeem(self, code: str, verifier: str) -> str:
        meta = self.metadata()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_url,
            "code_verifier": verifier,
        }
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        if (
            "client_secret_basic" in meta.auth_methods
            or "client_secret_post" not in meta.auth_methods
        ):
            # RFC 6749, 2.3.1: each part is form-encoded before joining.
            pair = f"{quote(self.client_id, safe='')}:{quote(self._client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form |= {"client_id": self.client_id, "client_secret": self._client_secret}
        status, body = self.http("POST", meta.token_endpoint, headers, urlencode(form).encode())
        if status != 200:
            # The body may echo request details; log only the status and the error code.
            error = None
            with suppress(ValueError, AttributeError):
                error = json.loads(body).get("error")
            raise OidcError(f"Token endpoint refused the code: {status} {error!s:.40}")
        try:
            id_token = json.loads(body)["id_token"]
        except (ValueError, KeyError, TypeError):
            raise OidcError("The token response has no ID token") from None
        if not isinstance(id_token, str):
            raise OidcError("The token response has no ID token")
        return id_token

    def _check_id_token(self, token: str, nonce: str) -> Identity:
        jwt = _jwt()
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OidcError("The ID token is malformed") from None
        alg = header.get("alg")
        if alg not in ALLOWED_ALGORITHMS or "crit" in header:
            # Checked before PyJWT sees the token: never "none", never HMAC with a public key.
            raise OidcError(f"Unsupported ID token algorithm {alg!s:.20}")
        kid = header.get("kid") if isinstance(header.get("kid"), str) else None
        claims = None
        for candidate in self._signing_keys(kid):
            if not _key_fits(candidate, alg):
                continue
            try:
                claims = jwt.decode(
                    token,
                    key=candidate.key,
                    algorithms=[alg],
                    audience=self.client_id,
                    issuer=self.issuer,
                    leeway=CLOCK_LEEWAY_S,
                    options={
                        "verify_signature": True,
                        "verify_exp": True,
                        "verify_nbf": True,
                        "verify_iat": True,
                        "verify_iss": True,
                        "verify_aud": True,
                        "require": ["exp", "iat", "iss", "aud", "sub", "nonce"],
                    },
                )
                break
            except jwt.InvalidSignatureError:
                continue  # perhaps another key with the same kid
            except jwt.ExpiredSignatureError:
                raise OidcError("The ID token has expired") from None
            except jwt.ImmatureSignatureError:
                raise OidcError("The ID token is not valid yet; check the server clock") from None
            except jwt.InvalidIssuerError:
                raise OidcError("The ID token comes from another issuer") from None
            except jwt.InvalidAudienceError:
                raise OidcError("The ID token is for another application") from None
            except jwt.MissingRequiredClaimError as exc:
                raise OidcError(f"The ID token lacks the {exc.claim} claim") from None
            except (jwt.PyJWTError, TypeError, ValueError):
                raise OidcError("The ID token is malformed or invalid") from None
        if claims is None:
            raise OidcError("The ID token signature does not verify")

        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        if len(audiences) > 1 and claims.get("azp") != self.client_id:
            raise OidcError("The ID token was issued to another party")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(
            claims["nonce"], nonce
        ):
            raise OidcError("The ID token's nonce does not match this sign-in")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject or len(subject) > 255:
            raise OidcError("The ID token has no usable subject")
        return Identity(
            subject=subject,
            groups=self._groups(claims),
            name=_short(claims.get("name")) or _short(claims.get("preferred_username")),
            email=_short(claims.get("email")),
        )

    def _groups(self, claims: dict) -> tuple[str, ...]:
        value = claims.get(self.groups_claim)
        if self.groups_claim == "email" and claims.get("email_verified") is not True:
            return ()  # matching on an address the provider has not verified would be unsafe
        if isinstance(value, str):
            return (value,)
        if isinstance(value, list):
            return tuple(v for v in value if isinstance(v, str))
        if "_claim_names" in claims:
            log.warning(
                "The ID token holds too many groups to list them (Entra ID group overage). "
                "Assign groups to the app registration, or emit only those groups"
            )
        return ()


_EC_CURVES = {"ES256": "secp256r1", "ES384": "secp384r1", "ES512": "secp521r1"}


def _key_fits(candidate: SigningKey, alg: str) -> bool:
    """The token's algorithm must suit the key: RS/PS need RSA, ES needs its own curve."""
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    if candidate.algorithm is not None and candidate.algorithm != alg:
        return False
    if alg.startswith(("RS", "PS")):
        return isinstance(candidate.key, rsa.RSAPublicKey)
    return (
        isinstance(candidate.key, ec.EllipticCurvePublicKey)
        and candidate.key.curve.name == _EC_CURVES[alg]
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _short(value: object, limit: int = 200) -> str | None:
    return value[:limit] if isinstance(value, str) and value.strip() else None
