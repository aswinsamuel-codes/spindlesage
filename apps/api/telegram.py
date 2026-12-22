"""Sends phone alerts through a Telegram bot. Send only: it never reads messages or commands.

Telegram puts the bot token in the address. No error may therefore carry the address, or an
exception from urllib, which would contain it.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request

from core.event_engine.notifications import SendError

API = "https://api.telegram.org"
TIMEOUT_S = 10.0
MAX_REPLY_BYTES = 64 * 1024
MAX_WAIT_S = 24 * 3600


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None  # the redirect is then raised as an HTTPError


class TelegramSender:
    def __init__(self, token: str, chat_id: str, api: str = API, timeout_s: float = TIMEOUT_S):
        self._url = f"{api}/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._timeout_s = timeout_s
        self._opener = urllib.request.build_opener(_NoRedirect)

    def __call__(self, text: str) -> None:
        error = self._post(text)
        if error is not None:
            raise error  # outside any except block, so no urllib error is chained to it

    def _post(self, text: str) -> SendError | None:
        try:
            request = urllib.request.Request(
                self._url,
                data=json.dumps({"chat_id": self._chat_id, "text": text}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self._opener.open(request, timeout=self._timeout_s) as response:
                status, body = response.status, response.read(MAX_REPLY_BYTES)
        except urllib.error.HTTPError as exc:
            with exc:
                return _refused(exc.code, _read(exc))
        except (OSError, http.client.HTTPException, ValueError):
            return SendError("unreachable")
        if status == 200 and _object(body).get("ok") is True:
            return None
        return SendError("unexpected_reply")


def _read(response) -> bytes:
    try:
        return response.read(MAX_REPLY_BYTES)
    except (OSError, http.client.HTTPException, ValueError):
        return b""


def _object(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _refused(status: int, body: bytes) -> SendError:
    if status in (401, 404):
        return SendError("token_refused", config=True)
    if status in (400, 403):  # an unknown chat, or the bot is blocked or not in the group
        return SendError("chat_refused", config=True)
    if status == 429:
        parameters = _object(body).get("parameters")
        wait = parameters.get("retry_after") if isinstance(parameters, dict) else None
        valid = type(wait) is int and wait > 0
        return SendError("rate_limited", retry_after_s=min(wait, MAX_WAIT_S) if valid else None)
    return SendError("server_error" if status >= 500 else "unexpected_reply")
