"""Talking to Telegram: the client interface, the Bot API client and a recording fake."""

from kita_service.telegram.client import (
    API_BASE,
    DOWNLOAD_METHOD,
    BotApiClient,
    TelegramClient,
    TelegramError,
    redact,
)
from kita_service.telegram.fake import FakeTelegramClient, SentCall
from kita_service.telegram.updates import (
    CallbackQuery,
    Document,
    Entity,
    Message,
    Update,
    parse_message,
    parse_update,
)

__all__ = [
    "API_BASE",
    "DOWNLOAD_METHOD",
    "BotApiClient",
    "CallbackQuery",
    "Document",
    "Entity",
    "FakeTelegramClient",
    "Message",
    "SentCall",
    "TelegramClient",
    "TelegramError",
    "Update",
    "parse_message",
    "parse_update",
    "redact",
]
