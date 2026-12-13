"""Talking to Telegram: the client interface, the Bot API client and a recording fake."""

from kita_service.telegram.client import (
    API_BASE,
    BotApiClient,
    TelegramClient,
    TelegramError,
    redact,
)
from kita_service.telegram.fake import FakeTelegramClient, SentCall

__all__ = [
    "API_BASE",
    "BotApiClient",
    "FakeTelegramClient",
    "SentCall",
    "TelegramClient",
    "TelegramError",
    "redact",
]
