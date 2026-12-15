"""The Telegram client interface and its Bot API implementation (plain HTTPS with httpx).

The bot token is part of every request URL (`/bot<token>/<method>`, and `/file/bot<token>/<path>`
for a download). It must never reach a log record or an exception message: the
`httpx`/`httpcore` loggers are kept at WARNING (httpx logs each request URL at INFO), and every
error message is built here, without the URL.

A `BotApiClient` is not meant to be used from two threads at once: the service gives the bot's
poller its own client, next to the one the pipeline sends the posts with.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

import httpx

from kita_service.telegram.updates import Update, parse_update

API_BASE = "https://api.telegram.org"
DEFAULT_TIMEOUT = 120.0
"""Seconds per request: uploads of up to 50 MB over a slow line take a while."""
POLL_MARGIN = 10.0
"""Seconds a `getUpdates` request may take beyond its long-poll timeout before httpx gives up."""
DOWNLOAD_METHOD = "download"
"""The method name in a `TelegramError` of the file download itself (after `getFile`)."""

_HTTP_LOGGERS = ("httpx", "httpcore")

Button = tuple[str, str]
"""An inline keyboard button: (text, callback_data); `callback_data` is at most 64 bytes."""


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

    def send_photo(
        self,
        chat_id: str,
        photo: Path,
        caption: str | None = None,
        buttons: Sequence[Button] = (),
    ) -> int:
        """Send one JPEG as a photo, with an optional caption and inline keyboard `buttons`
        (one row)."""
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

    def get_updates(
        self, offset: int | None, timeout: int, allowed_updates: Sequence[str] = ("message",)
    ) -> list[Update]:
        """Long-poll for updates from `offset` on (which acknowledges every earlier one), waiting
        up to `timeout` seconds for one to arrive. Returns an empty list if none did."""
        ...

    def download_file(self, file_id: str, dest: Path) -> Path:
        """Download the file `file_id` (at most 20 MB, the Bot API's limit) to `dest`."""
        ...

    def set_my_commands(self, commands: Sequence[tuple[str, str]]) -> None:
        """Set the bot's command menu: (command without `/`, description) pairs."""
        ...

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        """Answer a button tap; with `text`, Telegram shows it as a short notice."""
        ...

    def remove_buttons(self, chat_id: str, message_id: int) -> None:
        """Remove the inline keyboard from the message `message_id` (`editMessageReplyMarkup`)."""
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

    def send_photo(
        self,
        chat_id: str,
        photo: Path,
        caption: str | None = None,
        buttons: Sequence[Button] = (),
    ) -> int:
        data = {"chat_id": chat_id, **_caption(caption)}
        if buttons:
            data["reply_markup"] = _keyboard(buttons)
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

    def get_updates(
        self, offset: int | None, timeout: int, allowed_updates: Sequence[str] = ("message",)
    ) -> list[Update]:
        data = {"timeout": str(timeout), "allowed_updates": json.dumps(list(allowed_updates))}
        if offset is not None:
            data["offset"] = str(offset)
        result = self._call("getUpdates", data, timeout=timeout + POLL_MARGIN)
        if not isinstance(result, list):
            raise TelegramError("getUpdates", "unexpected result, not a list of updates")
        updates = [parse_update(item) for item in result if isinstance(item, dict)]
        return [update for update in updates if update is not None]

    def download_file(self, file_id: str, dest: Path) -> Path:
        result = self._call("getFile", {"file_id": file_id})
        file_path = result.get("file_path") if isinstance(result, dict) else None
        if not isinstance(file_path, str) or not file_path:
            # Telegram leaves the path out for a file over its download limit.
            raise TelegramError("getFile", "no file_path: the file cannot be downloaded")
        part = dest.with_name(f"{dest.name}.part")
        try:
            with self._http.stream("GET", f"/file/bot{self._token}/{file_path}") as response:
                if response.status_code != 200:
                    raise TelegramError(
                        DOWNLOAD_METHOD, f"HTTP {response.status_code}", response.status_code
                    )
                with part.open("wb") as out:
                    for chunk in response.iter_bytes():
                        out.write(chunk)
        except httpx.HTTPError as e:
            part.unlink(missing_ok=True)
            reason = self._redact(str(e) or type(e).__name__)
            raise TelegramError(DOWNLOAD_METHOD, f"request failed: {reason}") from None
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        part.replace(dest)
        return dest

    def set_my_commands(self, commands: Sequence[tuple[str, str]]) -> None:
        listed = [{"command": name, "description": text} for name, text in commands]
        self._call("setMyCommands", {"commands": json.dumps(listed, ensure_ascii=False)})

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        data = {"callback_query_id": callback_query_id}
        if text:
            data["text"] = text
        self._call("answerCallbackQuery", data)

    def remove_buttons(self, chat_id: str, message_id: int) -> None:
        data = {"chat_id": chat_id, "message_id": str(message_id), "reply_markup": _keyboard(())}
        self._call("editMessageReplyMarkup", data)

    def _call(
        self,
        method: str,
        data: Mapping[str, str],
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        try:
            response = self._http.post(
                f"/bot{self._token}/{method}",
                data=data,
                files=files,
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
            )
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


def _keyboard(buttons: Sequence[Button]) -> str:
    """An inline keyboard with `buttons` in one row, as JSON; no buttons: an empty keyboard."""
    row = [{"text": text, "callback_data": data} for text, data in buttons]
    return json.dumps({"inline_keyboard": [row] if row else []}, ensure_ascii=False)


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
    "DOWNLOAD_METHOD",
    "POLL_MARGIN",
    "BotApiClient",
    "Button",
    "TelegramClient",
    "TelegramError",
    "quiet_http_loggers",
    "redact",
]
