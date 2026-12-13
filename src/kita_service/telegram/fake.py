"""A `TelegramClient` that sends nothing and records every call, for tests and checks."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SentCall:
    """One recorded call: the method name, its chat, files, caption or text, the ids, and the
    message it answers (`reply_to`)."""

    method: str
    chat_id: str
    files: tuple[Path, ...] = ()
    caption: str | None = None
    text: str | None = None
    message_ids: tuple[int, ...] = ()
    reply_to: int | None = None


class FakeTelegramClient:
    """Records every call in `calls`; message ids count up from `first_id`.

    Set `fail_on` to a method name to raise `error` on the first call of that method.
    """

    def __init__(self, first_id: int = 1) -> None:
        self.calls: list[SentCall] = []
        self._next_id = first_id
        self.fail_on: str | None = None
        self.error: Exception | None = None

    def send_photo(self, chat_id: str, photo: Path, caption: str | None = None) -> int:
        (message_id,) = self._record("sendPhoto", chat_id, (photo,), caption=caption)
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

    def _record(
        self,
        method: str,
        chat_id: str,
        files: tuple[Path, ...],
        caption: str | None = None,
        text: str | None = None,
        reply_to: int | None = None,
    ) -> tuple[int, ...]:
        if self.fail_on == method and self.error is not None:
            self.fail_on = None
            raise self.error
        count = max(len(files), 1)
        ids = tuple(range(self._next_id, self._next_id + count))
        self._next_id += count
        self.calls.append(SentCall(method, chat_id, files, caption, text, ids, reply_to))
        return ids
