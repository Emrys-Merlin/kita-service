"""A `TelegramClient` that sends nothing and records every call, for tests and checks."""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from kita_service.telegram.client import Button
from kita_service.telegram.updates import Update

IDLE_WAIT = 0.01
"""Seconds `get_updates` waits when nothing is pending, standing in for the long poll, so a
poller running against the fake does not spin."""


@dataclass(frozen=True)
class SentCall:
    """One recorded call: the method name, its chat, files, caption or text, the ids, the
    message it answers (`reply_to`) and its inline keyboard `buttons`.

    `answerCallbackQuery` is recorded with the query id as `callback_query_id` and the notice as
    `text`; `editMessageReplyMarkup` (`remove_buttons`) with the message id in `message_ids`.
    Neither gets a new message id.
    """

    method: str
    chat_id: str
    files: tuple[Path, ...] = ()
    caption: str | None = None
    text: str | None = None
    message_ids: tuple[int, ...] = ()
    reply_to: int | None = None
    buttons: tuple[Button, ...] = ()
    callback_query_id: str | None = None


class FakeTelegramClient:
    """Records every sent message in `calls`; message ids count up from `first_id`.

    Set `fail_on` to a method name to raise `error` on the first call of that method.

    Receiving: `updates` are the updates Telegram holds; `get_updates` returns those from its
    `offset` on and forgets the earlier ones, as Telegram does. Each call is recorded in `polls`
    as (offset, timeout, allowed_updates) and first calls `on_poll`, if set; `poll_errors` are
    raised one per call before anything is returned. `files` maps a file id to the bytes
    `download_file` writes; `downloads` records the ids. `set_my_commands` stores `commands`.
    """

    def __init__(self, first_id: int = 1) -> None:
        self.calls: list[SentCall] = []
        self._next_id = first_id
        self.fail_on: str | None = None
        self.error: Exception | None = None
        self.updates: list[Update] = []
        self.polls: list[tuple[int | None, int, tuple[str, ...]]] = []
        self.poll_errors: list[Exception] = []
        self.on_poll: Callable[[], None] | None = None
        self.files: dict[str, bytes] = {}
        self.downloads: list[str] = []
        self.commands: list[tuple[str, str]] | None = None
        self._lock = threading.Lock()

    def send_photo(
        self,
        chat_id: str,
        photo: Path,
        caption: str | None = None,
        buttons: Sequence[Button] = (),
    ) -> int:
        (message_id,) = self._record(
            "sendPhoto", chat_id, (photo,), caption=caption, buttons=tuple(buttons)
        )
        return message_id

    def send_media_group(
        self, chat_id: str, photos: Sequence[Path], caption: str | None = None
    ) -> list[int]:
        return list(self._record("sendMediaGroup", chat_id, tuple(photos), caption=caption))

    def send_document(self, chat_id: str, document: Path, caption: str | None = None) -> int:
        (message_id,) = self._record("sendDocument", chat_id, (document,), caption=caption)
        return message_id

    def send_message(self, chat_id: str, text: str, reply_to: int | None = None) -> int:
        (message_id,) = self._record("sendMessage", chat_id, (), text=text, reply_to=reply_to)
        return message_id

    def get_updates(
        self, offset: int | None, timeout: int, allowed_updates: Sequence[str] = ("message",)
    ) -> list[Update]:
        with self._lock:
            self.polls.append((offset, timeout, tuple(allowed_updates)))
        if self.on_poll is not None:
            self.on_poll()
        with self._lock:
            if self.poll_errors:
                raise self.poll_errors.pop(0)
            if offset is not None:
                self.updates = [u for u in self.updates if u.update_id >= offset]
            pending = list(self.updates)
        if not pending:
            threading.Event().wait(IDLE_WAIT)
        return pending

    def download_file(self, file_id: str, dest: Path) -> Path:
        if self.fail_on == "download_file" and self.error is not None:
            self.fail_on = None
            raise self.error
        self.downloads.append(file_id)
        dest.write_bytes(self.files[file_id])
        return dest

    def set_my_commands(self, commands: Sequence[tuple[str, str]]) -> None:
        if self.fail_on == "set_my_commands" and self.error is not None:
            self.fail_on = None
            raise self.error
        self.commands = list(commands)

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        self._fail("answerCallbackQuery")
        with self._lock:
            self.calls.append(
                SentCall("answerCallbackQuery", "", text=text, callback_query_id=callback_query_id)
            )

    def remove_buttons(self, chat_id: str, message_id: int) -> None:
        self._fail("editMessageReplyMarkup")
        with self._lock:
            self.calls.append(
                SentCall("editMessageReplyMarkup", chat_id, message_ids=(message_id,))
            )

    def _fail(self, method: str) -> None:
        if self.fail_on == method and self.error is not None:
            self.fail_on = None
            raise self.error

    def _record(
        self,
        method: str,
        chat_id: str,
        files: tuple[Path, ...],
        caption: str | None = None,
        text: str | None = None,
        reply_to: int | None = None,
        buttons: tuple[Button, ...] = (),
    ) -> tuple[int, ...]:
        self._fail(method)
        with self._lock:
            count = max(len(files), 1)
            ids = tuple(range(self._next_id, self._next_id + count))
            self._next_id += count
            call = SentCall(method, chat_id, files, caption, text, ids, reply_to, buttons)
            self.calls.append(call)
            return ids
