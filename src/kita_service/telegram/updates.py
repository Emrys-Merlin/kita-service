"""What the bot receives: updates from `getUpdates`, parsed into the few fields kita-service reads.

Parsing never fails: a field that is missing or has the wrong type becomes None (or empty), so
an update Telegram adds fields to, or one of a kind kita-service does not handle, is simply
recorded and skipped. `Update.kind` names the update's kind (`message`, `callback_query`, …):
the one key besides `update_id`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, TypeIs


@dataclass(frozen=True)
class Document:
    """A file sent as a document (not as a photo)."""

    file_id: str
    file_name: str | None = None
    mime_type: str | None = None
    file_size: int | None = None
    """In bytes; Telegram may leave it out."""


@dataclass(frozen=True)
class Entity:
    """A marked-up part of a text or caption; `offset` and `length` count UTF-16 code units."""

    type: str
    offset: int
    length: int


@dataclass(frozen=True)
class Message:
    """A message: `text` is its text or, for a document or photo, its caption (with the
    matching entities)."""

    message_id: int
    chat_id: str
    """The chat's numeric id, as a string (like `TELEGRAM_CHAT_ID`)."""
    text: str = ""
    entities: tuple[Entity, ...] = ()
    document: Document | None = None
    reply_to: Message | None = None
    """The message this one answers, if it is a reply."""
    from_bot: bool = False
    """Sent by a bot (a reply to one of this bot's messages has `reply_to.from_bot`)."""


@dataclass(frozen=True)
class CallbackQuery:
    """A tap on an inline keyboard button: its id (for `answerCallbackQuery`), the button's
    `callback_data`, and the message the button is on."""

    id: str
    data: str | None = None
    message: Message | None = None


@dataclass(frozen=True)
class Update:
    """One update. `message` is set for the kind `message`, `callback_query` for the kind
    `callback_query`; `raw` is the whole JSON object, for kinds that are not parsed into fields
    (yet)."""

    update_id: int
    kind: str
    message: Message | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    callback_query: CallbackQuery | None = None

    @property
    def chat_id(self) -> str | None:
        """The chat the update comes from, if kita-service can tell: the message's chat, or for
        a button tap the chat of the message the button is on."""
        if self.message is not None:
            return self.message.chat_id
        if self.callback_query is not None and self.callback_query.message is not None:
            return self.callback_query.message.chat_id
        return None


def parse_update(data: Mapping[str, Any]) -> Update | None:
    """The update in `data`, or None if it has no integer `update_id`."""
    update_id = data.get("update_id")
    if not _is_int(update_id):
        return None
    kinds = [key for key in data if key != "update_id"]
    kind = kinds[0] if kinds else "unknown"
    raw_message = data.get("message")
    message = parse_message(raw_message) if isinstance(raw_message, Mapping) else None
    raw_query = data.get("callback_query")
    query = _callback_query(raw_query) if isinstance(raw_query, Mapping) else None
    return Update(update_id, kind, message, data, query)


def _callback_query(data: Mapping[str, Any]) -> CallbackQuery | None:
    query_id = data.get("id")
    if not isinstance(query_id, str):
        return None
    payload = data.get("data")
    raw_message = data.get("message")
    message = parse_message(raw_message) if isinstance(raw_message, Mapping) else None
    return CallbackQuery(query_id, payload if isinstance(payload, str) else None, message)


def parse_message(data: Mapping[str, Any], *, nested: bool = False) -> Message | None:
    """The message in `data`, or None without a message id or chat id. The message it answers
    is parsed one level deep."""
    message_id = data.get("message_id")
    chat = data.get("chat")
    chat_id = chat.get("id") if isinstance(chat, Mapping) else None
    if not _is_int(message_id) or not _is_int(chat_id):
        return None
    text = data.get("text")
    entities = data.get("entities")
    if not isinstance(text, str):
        text = data.get("caption")
        entities = data.get("caption_entities")
    reply = data.get("reply_to_message")
    sender = data.get("from")
    return Message(
        message_id=message_id,
        chat_id=str(chat_id),
        text=text if isinstance(text, str) else "",
        entities=_entities(entities),
        document=_document(data.get("document")),
        reply_to=parse_message(reply, nested=True)
        if isinstance(reply, Mapping) and not nested
        else None,
        from_bot=isinstance(sender, Mapping) and sender.get("is_bot") is True,
    )


def _entities(raw: object) -> tuple[Entity, ...]:
    if not isinstance(raw, list):
        return ()
    entities = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        kind, offset, length = item.get("type"), item.get("offset"), item.get("length")
        if isinstance(kind, str) and _is_int(offset) and _is_int(length):
            entities.append(Entity(kind, offset, length))
    return tuple(entities)


def _document(raw: object) -> Document | None:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("file_id"), str):
        return None
    name, mime, size = raw.get("file_name"), raw.get("mime_type"), raw.get("file_size")
    return Document(
        file_id=raw["file_id"],
        file_name=name if isinstance(name, str) else None,
        mime_type=mime if isinstance(mime, str) else None,
        file_size=size if _is_int(size) else None,
    )


def _is_int(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool)


__all__ = [
    "CallbackQuery",
    "Document",
    "Entity",
    "Message",
    "Update",
    "parse_message",
    "parse_update",
]
