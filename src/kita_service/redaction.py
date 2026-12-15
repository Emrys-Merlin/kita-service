"""Removing secrets from text: from the error messages sent to the chat and from the log.

`redact` replaces known secrets (the bot token) by value and anything that looks like a
credential (`user:password@`, `Bearer …`, `token=…`, `"refresh_token": "…"`, long opaque runs)
by `***`. It only replaces: lines are neither joined nor cut, so a log line keeps its shape.

`RedactingFilter`, installed on every log handler by the CLI, applies it to each record: the
message, the exception text with its traceback and the stack info.
"""

import logging
import re
import traceback
from collections.abc import Iterable, Sequence

MASK = "***"
_DONE = "_kita_redacted"
"""The record attribute that marks a record `RedactingFilter` has redacted already."""

# Things that look like credentials, replaced by MASK. Known secrets are also removed by value.
_SECRETS = (
    # A Telegram bot token: digits, a colon, a long run of letters, digits, '-', '_'.
    (re.compile(r"(?<!\d)\d{5,}:[A-Za-z0-9_-]{30,}"), MASK),
    # user:password@ in a URL.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), rf"\1{MASK}@"),
    # Authorization headers.
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {MASK}"),
    # key = value, key: value, "key": "value" for credential-like keys (rclone's config and
    # OAuth JSON: access_token, refresh_token, client_secret, password, pass, …).
    (
        re.compile(
            r"""(?ix)
            (["']?\b[a-z_]*(?:token|secret|password|passwd|pass|api_?key)\b["']?
            [ \t]*[:=][ \t]*["']?)
            [^\s"',;}&]+
            """
        ),
        rf"\1{MASK}",
    ),
    # Any other long run of letters and digits with both in it (an opaque token); not lowercase
    # hex, which is a digest (the sha256 of a file in the log), not a credential.
    (
        re.compile(
            r"\b(?![0-9a-f]+\b)(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{32,}\b"
        ),
        MASK,
    ),
)


def redact_values(text: str, secrets: Iterable[str]) -> str:
    """`text` with every occurrence of each non-empty secret replaced by `***`."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, MASK)
    return text


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """`text` without the known `secrets` and without anything that looks like a credential.

    Only replaces: whitespace, line breaks and length stay as they are (apart from the
    replaced parts)."""
    text = redact_values(text, secrets)
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """A handler filter that redacts each record in place: message, exception, stack info.

    The record is changed, not dropped: the message becomes the redacted `getMessage()` (with
    no args left), the formatted traceback goes to `exc_text` (which formatters use instead of
    formatting `exc_info` again), and `stack_info` is redacted too. A record that passed the
    filter once is left alone the next time (several handlers share one record).
    """

    def __init__(self, secrets: Sequence[str] = ()) -> None:
        super().__init__()
        self.secrets = tuple(s for s in secrets if s)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.__dict__.get(_DONE):
            return True
        record.msg = redact(record.getMessage(), self.secrets)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip("\n")
        if record.exc_text:
            record.exc_text = redact(record.exc_text, self.secrets)
        if record.stack_info:
            record.stack_info = redact(record.stack_info, self.secrets)
        record.__dict__[_DONE] = True
        return True


def install_log_redaction(
    secrets: Sequence[str] = (), logger: logging.Logger | None = None
) -> None:
    """Add a `RedactingFilter` with `secrets` to every handler of `logger` (default: the root
    logger), so third-party loggers that propagate there are covered as well."""
    log_filter = RedactingFilter(secrets)
    for handler in (logger or logging.getLogger()).handlers:
        handler.addFilter(log_filter)


__all__ = ["MASK", "RedactingFilter", "install_log_redaction", "redact", "redact_values"]
