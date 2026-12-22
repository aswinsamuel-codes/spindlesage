# Security model

SpindleSage 0.2 is a research build for one trusted host or lab network. Built-in telemetry is simulated, the risk model is trained on synthetic data, and the sound and leak checks are experimental, not validated on real machines and not safety devices. This page records what SpindleSage protects, how, and what is still missing.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).

## SpindleSage never controls machines

This is the most important control, and it is structural:

- No API endpoint, gateway, camera watcher or agent action sends anything to a PLC, CNC, OPC UA node or MQTT actuation topic.
- Gateways only read (OPC UA) or subscribe (MQTT). The camera watcher only reads video.
- The agent only proposes. Operational actions become approval requests that a maintenance lead decides, and a person acts on the machine by hand.
- Phone alerts are send only. Nothing is read back from Telegram, so nobody can approve or acknowledge from a phone.
- Tests scan the gateway source for write calls and check that the simulated OPC UA server refuses writes. The API simply has no endpoint that talks to a machine; this is checked by review, not by a dedicated test.

## Assets

| Asset | Why it matters |
|---|---|
| Machines and people on the shop floor | The worst outcome is a machine doing something unsafe, or people trusting a missed leak |
| Approval decisions and the audit trail | They must show truthfully who decided what, and when |
| API keys | They grant roles, including approving maintenance actions and reporting leaks |
| Company sign-in sessions and the OIDC client secret | A session acts as its person until it ends; the secret lets a server act as SpindleSage towards the identity provider |
| Leak pictures | They can show people |
| Camera addresses | They usually contain a camera password |
| Telegram bot token, AI provider keys | Sending messages as the bot; billing and data exposure |
| Telemetry and maintenance history | Operational data that could reveal production details |

## Trust boundaries

```
 [Machines / OPC UA servers] --read--> [OPC UA collector] --ingest key--> [API]
 [MQTT broker] --subscribe-----------> [MQTT bridge] -----ingest key-----> [API]
 [CCTV recorder] --RTSP, view-only---> [Camera watcher] --ingest key, still picture--> [API]
 [Browser dashboard] --user key, or session cookie + CSRF token, same origin-------> [API]
 [Browser] <--redirect--> [Identity provider]   (company sign-in, only when set up)
 [API] --HTTPS, client secret + PKCE verifier--> [Identity provider] (code for ID token)
 [API] --HTTPS--> Anthropic or OpenAI   (only engines and sound providers the owner turned on)
 [API] --HTTPS--> Telegram              (only when phone alerts are set up; send only)
```

## Threats and controls

| Threat | Example | Control | Where | Verified by |
|---|---|---|---|---|
| **Tampering with machines** | Agent or attacker sends a command to a CNC | No control path exists (see above) | `integrations/`, `apps/api/app.py` | `tests/test_integrations.py`; API by review |
| **Elevation of privilege** | Technician approves their own work | Roles, maintenance-lead-only decisions, four-eyes rule, admin cannot approve | `core/event_engine/` | `tests/test_api.py` |
| **Repudiation** | Someone denies a decision | Recommendations, approval decisions, sound checks, leak alerts and acknowledgements, picture deletion, camera retirement and test messages are written with actor and role to a hash-chained audit trail, in the same transaction. Telemetry and camera heartbeats are **not** audited | `core/event_engine/store.py` | Audit chain tests |
| **Tampering with records** | Editing the database to rewrite history | Hash chain plus `/audit/verify`. It detects tampering but cannot prevent it (see gaps) | `store.py` | Audit chain tests |
| **Spoofing a user** | Stolen or guessed API key | 256-bit random keys stored only as SHA-256 hashes, constant-time compare, failed sign-ins logged and throttled (20 a minute per address), keys kept only in the browser tab's `sessionStorage` | `apps/api/auth.py`, `security.py` | `tests/test_api.py` |
| **Spoofing a person through company sign-in** (experimental: tested only against a local stand-in provider so far) | Forged or replayed ID token, stolen code, login CSRF, a key named like someone's company identity | Issuer, endpoints and callback must be `https` (plain `http` only on `localhost` with `SPINDLESAGE_OIDC_ALLOW_HTTP_LOCALHOST=1`, for testing). Authorization-code flow with PKCE (S256) run on the server with the client secret; state and nonce are single-use and expire after 10 minutes; the callback must come from the browser that started the sign-in (a SameSite=Lax binding cookie). ID tokens are checked with PyJWT (`oidc` extra). Only asymmetric algorithms are accepted (RS256/384/512, PS256/384/512, ES256/384/512); `none` and HS256/384/512 are refused before PyJWT sees the token, HMAC (`oct`) keys in the JWKS are ignored, and the algorithm must suit the key (RSA, or the EC curve it names) and the JWK's own `alg`. The token must be signed by a key from the issuer's JWKS (RSA at least 2048 bits), for this client (`aud`, `azp`), from the configured issuer, with `exp`, `iat`, `iss`, `aud`, `sub` and the sign-in's nonce present and valid, and `nbf` (if present) passed. Identities are `sso:<sub>`; key user IDs may not start with `sso:`. No ID or access token is kept or sent to the browser | `apps/api/oidc.py`, `app.py` | `tests/test_oidc.py` |
| **Session theft and cross-site requests** | A script or another site uses a signed-in person's session | The session cookie is `__Host-`, Secure, HttpOnly and SameSite=Strict, holds 256 random bits and is stored on the server only as a SHA-256 hash, in the `oidc_sessions` table, so a copy of the database cannot be used to sign in. It ends after `SPINDLESAGE_OIDC_SESSION_HOURS` (8) or at sign-out; ended sessions are deleted. Every write made with the cookie, sign-out included, needs the session's CSRF token in `X-CSRF-Token`; that token is derived from the session token by a one-way hash, so it reveals nothing about the cookie and is not stored. Key requests need none: browsers never add that header on their own | `apps/api/sessions.py`, `app.py` | `tests/test_oidc.py` |
| **Wrong role from the identity provider** | A person in no SpindleSage group, or in admin and lead groups | Only groups listed in `SPINDLESAGE_OIDC_ROLE_GROUPS` count; no match means no access; admin with any other role is refused; company sign-in can never grant `ingest`. Refusals are audited | `core/event_engine/roles.py` | `tests/test_oidc.py` |
| **Self-approval by switching sign-in** | A lead requests with their key and approves through the company sign-in | The four-eyes rule compares stable user IDs: `sso:<sub>`, never name or e-mail. A person's key entry can be linked to their subject (`keys link`), so both sign-ins are the same user. `SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE=0` leaves keys only to machines and wall screens | `auth.py`, `approvals.py` | `tests/test_oidc.py` |
| **Disclosure of sign-in secrets** | Client secret, code or token in a log | The client secret is read only from the environment and is never in a `repr`, error or log line. Errors from the provider are logged by status and error code only. The access log hides the query of `/auth/callback` | `settings.py`, `oidc.py`, `app.py` | `tests/test_oidc.py` |
| **Spoofing telemetry or leaks** | A stolen ingest key reports fake readings, or raises or hides leak alerts | Ingest keys can be **bound to machines** (`--machine`); a bound key gets 403 for other machines' cameras and leaks, and its telemetry for other machines is rejected. Schema validation, out-of-order and future-time checks. The first picture of an alert is never replaced, and only the key that opened an alert can change its picture | `auth.py`, `core/event_engine/leaks.py` | `tests/test_leak_alerts.py` |
| **The wider ingest role** | In 0.1 an ingest key could only add telemetry; it can now also send camera status and leak alerts with pictures | Bind every camera and gateway key. The API logs a warning at start naming unbound ingest keys. `admin` keys can also ingest, for any machine: do not use them in gateways | `apps/api/app.py` | Start-up warning test |
| **Hiding a leak** | Covering the camera, switching off the lights | The camera reports "View blocked, not watching", and a camera that stops reporting shows "Offline" after 30 s. Phone alerts report both | `intelligence/vision/leak.py`, `leaks.py` | `tests/test_camera.py` |
| **Disclosure of pictures** | Leak pictures show people | Only technicians and leads can open them; deleted 30 days after acknowledgement by default; SQLite `secure_delete` overwrites deleted data in the file. Backups keep old pictures | `app.py`, `store.py` | `tests/test_leak_alerts.py` |
| **Disclosure of the camera password** | Address shown in a log or process list | The address is read only from `SPINDLESAGE_CAMERA_URL`; the watcher refuses it on the command line and never prints it; FFmpeg logging is silenced; video is not uploaded | `integrations/camera/` | `tests/test_camera.py` |
| **Disclosure through phone alerts** | Messages pass through Telegram's servers | Messages carry only machine ID, severity and time; no pictures, names, notes or links. The bot token is part of Telegram's address, so no error, log, status or `repr` contains the address | `apps/api/telegram.py`, `notifications.py` | `tests/test_notifications.py` |
| **Disclosure to AI providers** | Data sent to Anthropic or OpenAI | Off by default. The sound check sends measurements, a spectrogram and the machine model, never the audio. Providers must be named in `SPINDLESAGE_SOUND_PROVIDERS` | `intelligence/acoustic/` | `tests/test_acoustic.py` |
| **Cost abuse** | Many paid AI calls | 10 sound checks a minute per user, 20 AI calls an hour for the server, replies capped at 16,000 tokens; usage is audited. Experiment E needs explicit caps and a typed confirmation | `app.py`, `analysts.py` | `tests/test_acoustic.py`, `tests/test_sound_eval.py` |
| **LLM misuse** | Model invents evidence or overstates risk | Structured outputs, an evidence guard, fallback to rules, human approval anyway | `intelligence/agent/` | `tests/test_agent.py` |
| **Prompt injection via data** | Text in a manual or note steers the model | Manuals are local, curated files. Notes are not sent to the model. The model has no tools and cannot act | `intelligence/agent/` | Design; see gaps |
| **Information disclosure in the browser** | Data cached, or the page framed | `Cache-Control: no-store` on data, no CORS, security headers, a strict Content Security Policy on the dashboard. The microphone is allowed only for the dashboard's own page (`Permissions-Policy: microphone=(self)`), and only after the user clicks and the browser asks | `apps/api/security.py` | `tests/test_api.py` |
| **Denial of service** | Huge or endless request bodies | 1 MiB body limit, now also enforced for chunked bodies (413); 1,000 readings per batch; validation errors never echo the input; bounded buffers | `security.py`, `buffer.py`, `sink.py` | `tests/test_api.py` |
| **Supply chain** | Vulnerable or incompatible dependency | Lock files, licence review, `pip-audit` and `npm audit` in CI | `uv.lock`, `package-lock.json`, CI | CI `security` job |
| **Insecure transport** | Keys sent in clear text | The API binds to 127.0.0.1 by default and Docker publishes it on 127.0.0.1 only. Gateways warn when sending a key over plain HTTP to another host | `apps/api/__main__.py`, `compose.yaml`, `sink.py` | Manual |

## Docker hardening

From `Dockerfile` and `compose.yaml` (not yet built on a real host; see [docker.md](docker.md#first-build-checklist)):

- Runs as user 10001, not root. Read-only root file system, `/tmp` in memory, all Linux capabilities dropped, `no-new-privileges`.
- Never privileged, no host networking, no Docker socket.
- No secrets, keys, databases or datasets in the image. Secrets come from `.env` at run time; the camera's secrets sit in their own `.env.camera-N` so the API never sees the camera password.
- `.dockerignore` is an allow-list.
- Base images are pinned to exact tags, not yet to digests.

## Automated checks

| Check | Tool | Run |
|---|---|---|
| Static analysis | bandit | CI `security` job |
| Known vulnerabilities | pip-audit over the locked Python packages, npm audit | CI `security` job |
| Security behaviour | the pytest suites above | CI `test` job |

`uv.lock` holds 71 third-party Python packages (plus SpindleSage itself). The last recorded manual scan was for 0.1.0 on 2026-11-22; it has not been repeated for 0.2.

## Known gaps before any real deployment

1. **TLS.** Serve the API only behind HTTPS, and keep it off untrusted networks.
2. **Audit anchoring.** Copy the latest audit hash to write-once storage, or sign it, so a full rewrite of the database is detectable too.
3. **Identity.** Company sign-in (OpenID Connect) is available but off by default ([installation.md](installation.md#company-sign-in-optional)). Until it is on and `SPINDLESAGE_KEY_SIGNIN_FOR_PEOPLE=0`, people sign in with keys, which have no expiry or rotation yet. Sign-out ends the SpindleSage session only, not the session at the identity provider. Group changes and account removals take effect at the next sign-in, at most `SPINDLESAGE_OIDC_SESSION_HOURS` later. Sessions survive restarts (they are in the database); to sign everyone out at once, delete the rows of `oidc_sessions` while the API is stopped.
4. **OPC UA and MQTT security.** Use signed and encrypted OPC UA endpoints with managed certificates; require broker authentication, TLS and per-topic ACLs.
5. **Company sign-in is experimental.** It has been tested only against a local stand-in identity provider, not yet against a real Entra ID, Okta, Google or Keycloak tenant. The public `/auth/login` is limited to 30 starts a minute per client address, and a provider that cannot be reached is asked again at most every 30 seconds (its key set at most once a minute).
6. **One process.** Rate limits, the failed sign-in throttle, sign-ins in progress at the identity provider and the phone-alert worker are in memory, per process. Run one API process. Behind a proxy, all users may share one address for the throttle.
7. **Existing ingest keys are unbound** until reissued with `--machine`.
8. **AI data handling.** Review what is sent to a provider, and its retention terms, before turning on the Claude engine or AI sound checks.
9. **Telegram.** A leaked bot token lets someone send messages as the bot and read what is sent to it in the group. It gives no access to SpindleSage itself. Revoke it with @BotFather. Message delivery is not guaranteed.
10. **Not a safety system.** Leak and sound checks are experimental. Keep certified detectors and site procedures.
11. **Penetration test.** No external security testing has been done.
