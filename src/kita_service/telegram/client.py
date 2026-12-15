"""The Telegram client interface and its Bot API implementation (plain HTTPS with httpx).

The bot token is part of every request URL (`/bot<token>/<method>`). It must never reach a log
record or an exception message: the `httpx`/`httpcore` loggers are kept at WARNING (httpx logs
each request URL at INFO), and every error message is built here, without the URL.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import httpx

API_BASE = "https://api.telegram.org"
DEFAULT_TIMEOUT = 120.0
"""Seconds per request: uploads of up to 50 MB over a slow line take a while."""

_HTTP_LOGGERS = ("httpx", "httpcore")


class TelegramError(Exception):
    """A Bot API call failed. Never contains the bot token."""

    def __init__(
        self,
        method: str,
        description: str,
        error_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        self.method = method
        self.description = description
        self.error_code = error_code
        self.retry_after = retry_after
        code = f" {error_code}" if error_code is not None else ""
        retry = f" (retry after {retry_after} s)" if retry_after is not None else ""
        super().__init__(f"telegram {method} failed{code}: {description}{retry}")


class TelegramClient(Protocol):
    """What kita-service needs from Telegram. Every method returns the sent message id(s).

    `chat_id` is the numeric chat ID (or `@channelname`) as a string.
    """

    def send_photo(self, chat_id: str, photo: Path, caption: str | None = None) -> int:
        """Send one JPEG as a photo, with an optional caption."""
        ...

    def send_media_group(
        self, chat_id: str, photos: Sequence[Path], caption: str | None = None
    ) -> list[int]:
        """Send 2–10 JPEGs as one album; the caption goes on the first photo."""
        ...

    def send_document(self, chat_id: str, document: Path, caption: str | None = None) -> int:
        """Send a file as a document."""
        ...

    def send_message(self, chat_id: str, text: str, reply_to: int | None = None) -> int:
        """Send a plain text message; with `reply_to`, as an answer to that message id."""
        ...


def quiet_http_loggers() -> None:
    """Keep httpx and httpcore below INFO: httpx logs every request URL, token included."""
    for name in _HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


class BotApiClient:
    """`TelegramClient` over the Bot API. Pass `transport` (e.g. `httpx.MockTransport`) in tests."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = API_BASE,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        quiet_http_loggers()
        self._token = token
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)

    def __repr__(self) -> str:
        return "BotApiClient(token=***)"

    def close(self) -> None:
        self._http.close()

    def send_photo(self, chat_id: str, photo: Path, caption: str | None = None) -> int:
        data = {"chat_id": chat_id, **_caption(caption)}
        files = {"photo": _jpeg(photo)}
        return _message_id(self._call("sendPhoto", data, files), "sendPhoto")

    def send_media_group(
        self, chat_id: str, photos: Sequence[Path], caption: str | None = None
    ) -> list[int]:
        files = {f"photo{i}": _jpeg(path) for i, path in enumerate(photos)}
        media = [
            {"type": "photo", "media": f"attach://{name}", **(_caption(caption) if i == 0 else {})}
            for i, name in enumerate(files)
        ]
        data = {"chat_id": chat_id, "media": json.dumps(media, ensure_ascii=False)}
        result = self._call("sendMediaGroup", data, files)
        if not isinstance(result, list):
            raise TelegramError("sendMediaGroup", "unexpected result, not a list of messages")
        return [_message_id(message, "sendMediaGroup") for message in result]

    def send_document(self, chat_id: str, document: Path, caption: str | None = None) -> int:
        data = {"chat_id": chat_id, **_caption(caption)}
        files = {"document": (document.name, document.read_bytes(), "application/pdf")}
        return _message_id(self._call("sendDocument", data, files), "sendDocument")

    def send_message(self, chat_id: str, text: str, reply_to: int | None = None) -> int:
        data = {"chat_id": chat_id, "text": text}
        if reply_to is not None:
            # Still sent if the message it answers was deleted in the meantime.
            parameters = {"message_id": reply_to, "allow_sending_without_reply": True}
            data["reply_parameters"] = json.dumps(parameters)
        result = self._call("sendMessage", data)
        return _message_id(result, "sendMessage")

    def _call(
        self,
        method: str,
        data: Mapping[str, str],
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
    ) -> Any:
        try:
            response = self._http.post(f"/bot{self._token}/{method}", data=data, files=files)
        except httpx.HTTPError as e:
            # httpx messages normally carry no URL, but redact anyway; `from None` keeps the
            # original exception (and its request URL) out of the traceback.
            reason = self._redact(str(e) or type(e).__name__)
            raise TelegramError(method, f"request failed: {reason}") from None
        return _result(method, response)

    def _redact(self, text: str) -> str:
        return redact(text, (self._token,))


def redact(text: str, secrets: Sequence[str]) -> str:
    """`text` with every occurrence of each non-empty secret replaced by `***`."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _caption(caption: str | None) -> dict[str, str]:
    return {"caption": caption} if caption else {}


def _jpeg(path: Path) -> tuple[str, bytes, str]:
    return (path.name, path.read_bytes(), "image/jpeg")


def _result(method: str, response: httpx.Response) -> Any:
    """The `result` of a Bot API response; `TelegramError` from its error JSON otherwise."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or "ok" not in body:
        raise TelegramError(
            method, f"HTTP {response.status_code}, not a Bot API response", response.status_code
        )
    if body["ok"] is True:
        return body.get("result")
    parameters = body.get("parameters")
    retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
    code = body.get("error_code")
    raise TelegramError(
        method,
        str(body.get("description") or "no description"),
        code if isinstance(code, int) else response.status_code,
        retry_after if isinstance(retry_after, int) else None,
    )


def _message_id(message: object, method: str) -> int:
    if isinstance(message, dict):
        message_id = message.get("message_id")
        if isinstance(message_id, int):
            return message_id
    raise TelegramError(method, "unexpected result, no message_id")


__all__ = [
    "API_BASE",
    "BotApiClient",
    "TelegramClient",
    "TelegramError",
    "quiet_http_loggers",
    "redact",
]
