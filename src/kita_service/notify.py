"""Telling the operator in the Telegram chat: error messages and the "nothing new" notice.

- `report_failure` logs a failed step with its traceback and sends the error message
  (`notify_error`): `[errors] template` with the step and a short, secret-free error text. The
  same error of the same step is sent at most once per ISO week, until a run succeeds
  (`run_succeeded`); a different error is sent at once. With `reply_to` the message answers
  that message (a command) and is always sent.
- `notify_nothing_new_if_due` sends `[notices] nothing_new` after a completed weekly check that
  posted nothing, if nothing at all was posted in that ISO week and no notice went out yet.

None of these functions raises: a failure to notify (Telegram is down, the state database is
locked) is only logged. Without a Telegram client (`Notifier.client is None`) they print what
would be sent and send and record nothing: the dry run.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from kita_service.clock import Clock, IsoWeek
from kita_service.config import Config
from kita_service.errors import FailedStep, StepFailed
from kita_service.pipeline import Echo, echo_text
from kita_service.store import Store
from kita_service.telegram import TelegramClient, redact
from kita_service.templates import TEXT_LIMIT, TemplateRenderError, caption_length, time_values

ERROR_LIMIT = 300
"""The error text in a message is cut to this many characters (with `…`)."""
MASK = "***"

logger = logging.getLogger(__name__)

# Things that look like credentials, replaced by MASK. The bot token is also removed by value.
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
            \s*[:=]\s*["']?)
            [^\s"',;}&]+
            """
        ),
        rf"\1{MASK}",
    ),
    # Any other long run of letters and digits with both in it (an opaque token).
    (re.compile(r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{32,}\b"), MASK),
)
# Log timestamps (rclone prefixes its messages with one): they would make every error unique.
_TIMESTAMP = re.compile(
    r"\b\d{4}[/-]\d{2}[/-]\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)


@dataclass(frozen=True)
class Notifier:
    """What the notifications need. `client` None: dry run, nothing is sent or recorded.

    `secrets` (the bot token) are removed from every error text by value.
    """

    config: Config
    store: Store
    clock: Clock
    client: TelegramClient | None = None
    chat_id: str = ""
    secrets: tuple[str, ...] = field(default=(), repr=False)
    echo: Echo = print

    @property
    def dry_run(self) -> bool:
        return self.client is None

    def week(self) -> IsoWeek:
        """The current ISO week in the config timezone."""
        return IsoWeek.of(self.clock.now(), self.config.timezone)


def error_text(error: BaseException | str, secrets: Sequence[str] = ()) -> str:
    """The error for a message: one line, no secrets, no timestamps, at most `ERROR_LIMIT`
    characters. The same failure gives the same text, which is what de-duplication compares."""
    text = error if isinstance(error, str) else str(error) or type(error).__name__
    text = redact(text, secrets)
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    text = " ".join(_TIMESTAMP.sub(" ", text).split())
    if len(text) > ERROR_LIMIT:
        text = text[: ERROR_LIMIT - 1].rstrip() + "…"
    return text or "unknown error"


def render_error(n: Notifier, step: str, error: str) -> str:
    """`[errors] template` for `step` and the error text; a fixed text if the template fails."""
    values = time_values(n.clock.now(), n.config.timezone) | {"step": step, "error": error}
    try:
        text = n.config.errors.template.render(values)
    except TemplateRenderError:
        logger.exception("errors.template failed; sending the error in a fixed text instead")
        text = f"kita-service: {step} failed — {error}"
    return _fit(text)


def report_failure(n: Notifier, failure: StepFailed, *, reply_to: int | None = None) -> int | None:
    """Log `failure` with its traceback and send the error message (`notify_error`).

    The one place a failed step is reported; `once`, the schedule and the bot's commands call it.
    Returns the error message's id, or None if none was sent.
    """
    logger.error(
        "%s failed: %s",
        failure.step,
        error_text(failure.cause, n.secrets),
        exc_info=failure.cause,
    )
    return notify_error(n, failure.step, failure.cause, reply_to=reply_to)


def notify_error(
    n: Notifier,
    step: FailedStep | str,
    error: BaseException | str,
    *,
    reply_to: int | None = None,
) -> int | None:
    """Send the error message for `step` to the chat, unless the same error of the same step was
    already sent this ISO week and no run has succeeded since.

    With `reply_to` it answers that message and is sent in any case (the operator is waiting for
    an answer). Never raises: a failure to send is logged. The id of the sent message, or None.
    """
    step = str(step)
    try:
        text_error = error_text(error, n.secrets)
        week = n.week()
        if reply_to is None and n.store.error_notified(week, step, text_error):
            logger.info("error message for %s not sent again in %s: %s", step, week, text_error)
            prefix = "Dry run: " if n.dry_run else ""
            n.echo(f"{prefix}error message not sent: the same error was sent in {week} already")
            return None
        text = render_error(n, step, text_error)
        if not text:
            logger.info("errors.template is empty: no error message sent")
            return None
        if n.client is None:
            echo_text(n.echo, "Dry run: would send the error message", text)
            return None
        message_id = n.client.send_message(n.chat_id, text, reply_to)
        n.store.record_error_notification(
            week, step, text_error, n.clock.now(), message_id, reply_to
        )
        n.echo(f"Sent the error message ({step})")
        return message_id
    except Exception:
        logger.exception("could not send the error message for step %s", step)
        return None


def run_succeeded(n: Notifier) -> None:
    """A run succeeded: errors sent before may be sent again when they come back. Never raises."""
    if n.dry_run:
        return
    try:
        n.store.resolve_error_notifications(n.clock.now())
    except Exception:
        logger.exception("could not record the successful run")


def notify_nothing_new_if_due(n: Notifier, week: IsoWeek, *, posted: int = 0) -> int | None:
    """Send the "nothing new" notice for `week`, if it is due. Call after the weekly check for
    `week` completed, having posted `posted` files.

    Due means: the check posted nothing, no completed post at all (any source, `/ingest`
    included) was started in `week`, and no notice was sent for `week` yet. The sent notice is
    recorded in the week's `weekly_checks` row. Never raises: a failure is logged and the notice
    stays due, for the next call. The id of the sent message, or None.
    """
    try:
        if posted or n.store.has_completed_post_in_week(week):
            return None
        if n.store.nothing_new_notice_sent(week):
            return None
        now = n.clock.now()
        text = _fit(n.config.notices.nothing_new.render(time_values(now, n.config.timezone)))
        if not text:
            logger.info("notices.nothing_new is empty: no notice sent")
            return None
        if n.client is None:
            echo_text(n.echo, "Dry run: would send the notice", text)
            return None
        message_id = n.client.send_message(n.chat_id, text)
        n.store.record_nothing_new_notice(week, n.clock.now(), message_id)
        n.echo(f"Sent the 'nothing new' notice for {week}")
        return message_id
    except Exception:
        logger.exception("could not send the 'nothing new' notice for %s; trying again later", week)
        return None


def _fit(text: str) -> str:
    """`text`, cut to Telegram's limit for a message (counted in UTF-16 code units)."""
    if caption_length(text) <= TEXT_LIMIT:
        return text
    encoded = text.encode("utf-16-le")[: (TEXT_LIMIT - 1) * 2]
    return encoded.decode("utf-16-le", errors="ignore") + "…"


__all__ = [
    "ERROR_LIMIT",
    "FailedStep",
    "Notifier",
    "StepFailed",
    "error_text",
    "notify_error",
    "notify_nothing_new_if_due",
    "render_error",
    "report_failure",
    "run_succeeded",
]
