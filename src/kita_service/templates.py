"""Jinja2 text templates: one shared variable table, a sandboxed environment, load-time checks.

Every template is compiled when the config loads. `compile_template` rejects a syntax error and
any variable outside the template's allowed set, so a typo fails at startup, not on Monday. Each
template draws its allowed set from the one table `VARIABLES`: the message gets the shared ones
(`MESSAGE_VARIABLES`: the time variables and the file's); the stamp also gets `page` and `caption`
(`STAMP_VARIABLES`); the error message gets the time variables, `step` and `error`
(`ERROR_VARIABLES`); the "nothing new" notice only the time variables (`NOTICE_VARIABLES`); the
name an ingested PDF is uploaded under the time variables, `original_name` and `ext`
(`INGEST_NAME_VARIABLES`); the bot's answers the time variables (`BOT_VARIABLES`), the question
for a note also `file_name` and `pages` (`NOTE_QUESTION_VARIABLES`), its reminder also
`remaining` (`NOTE_REMINDER_VARIABLES`), and the answer to a `/check` that asked about files
`count` (`CHECK_ASKED_VARIABLES`); the notice for a PDF left out of a post because it is over
Telegram's document limit the time variables, `file_name`, `size` and `limit`
(`PDF_TOO_LARGE_VARIABLES`); the answer to `/version` the time variables and `version`
(`VERSION_VARIABLES`), and no other template, so the version never reaches a forwarded post.
The table is documented in `docs/reference/templates.md`.
"""

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from zoneinfo import ZoneInfo

import jinja2
import jinja2.meta
from jinja2.sandbox import ImmutableSandboxedEnvironment

from kita_service.errors import ConfigError

# Telegram's caption limit (after entity parsing; kita-service sends plain text).
CAPTION_LIMIT = 1024
# Telegram's limit for the text of a message (`sendMessage`).
TEXT_LIMIT = 4096

# name -> what it holds. Every template draws its allowed set from here.
VARIABLES: Mapping[str, str] = {
    "date": "the date, DD.MM.YYYY",
    "now": "the current time (aware datetime in the config timezone)",
    "iso_week": "ISO calendar week, two digits (07)",
    "iso_year": "the year the ISO week belongs to (int)",
    "year": "calendar year (int)",
    "month": "month, two digits (07)",
    "day": "day of the month, two digits (07)",
    "file_name": "the PDF's file name without extension",
    "pages": "number of pages (int)",
    "note": "short text given with /ingest or --note; empty if none",
    "page": "number of the page being stamped (int); stamp only",
    "caption": "the post's message, rendered from message.template; stamp only",
    "step": "the step that failed: upload, fetch, render, stamp, message or send; errors only",
    "error": "the error, one line, shortened, secrets removed; errors only",
    "original_name": "the ingested PDF's file name without extension; ingest.name only",
    "ext": "the ingested PDF's extension in lower case, .pdf if it has none; ingest.name only",
    "remaining": "time left until the file is posted without a note, German text (6 Stunden); "
    "bot.note_reminder only",
    "count": "number of new files the check asked about (int); bot.check_asked only",
    "size": "the PDF's size, formatted (557.0 MB); notices.pdf_too_large only",
    "limit": "Telegram's size limit for a document, formatted (50.0 MB); "
    "notices.pdf_too_large only",
    "version": "the running version (X.Y.Z for a release); bot.version only",
}

# Realistic values for previews and the load-time length check. The fixed moment has a
# two-digit day and month, so its date is never shorter than a real one.
EXAMPLE_MOMENT = (2026, 12, 14, 18, 0)
EXAMPLE_FILE_NAME = "Wochenplan KW51"
EXAMPLE_PAGES = 4
EXAMPLE_NOTE = "Sommerfest"
EXAMPLE_PAGE = 1
EXAMPLE_STEP = "fetch"
EXAMPLE_ERROR = "list: rclone failed with exit code 3: directory not found"
EXAMPLE_ORIGINAL_NAME = "Wochenplan"
EXAMPLE_EXT = ".pdf"
DEFAULT_EXT = ".pdf"
EXAMPLE_REMAINING = "6 Stunden"
EXAMPLE_COUNT = 2
EXAMPLE_SIZE = "557.0 MB"
EXAMPLE_LIMIT = "50.0 MB"
EXAMPLE_VERSION = "1.4.0"

TIME_VARIABLES: frozenset[str] = frozenset(
    {"date", "now", "iso_week", "iso_year", "year", "month", "day"}
)
FILE_VARIABLES: frozenset[str] = frozenset({"file_name", "pages", "note"})
STAMP_ONLY: frozenset[str] = frozenset({"page", "caption"})
ERROR_ONLY: frozenset[str] = frozenset({"step", "error"})
INGEST_ONLY: frozenset[str] = frozenset({"original_name", "ext"})
MESSAGE_VARIABLES: frozenset[str] = TIME_VARIABLES | FILE_VARIABLES
STAMP_VARIABLES: frozenset[str] = MESSAGE_VARIABLES | STAMP_ONLY
ERROR_VARIABLES: frozenset[str] = TIME_VARIABLES | ERROR_ONLY
NOTICE_VARIABLES: frozenset[str] = TIME_VARIABLES
INGEST_NAME_VARIABLES: frozenset[str] = TIME_VARIABLES | INGEST_ONLY
BOT_VARIABLES: frozenset[str] = TIME_VARIABLES
NOTE_QUESTION_VARIABLES: frozenset[str] = TIME_VARIABLES | {"file_name", "pages"}
NOTE_REMINDER_VARIABLES: frozenset[str] = NOTE_QUESTION_VARIABLES | {"remaining"}
CHECK_ASKED_VARIABLES: frozenset[str] = TIME_VARIABLES | {"count"}
PDF_TOO_LARGE_VARIABLES: frozenset[str] = TIME_VARIABLES | {"file_name", "size", "limit"}
VERSION_VARIABLES: frozenset[str] = TIME_VARIABLES | {"version"}


class TemplateRenderError(Exception):
    """A template failed at run time, or its text is too long; the message names the template."""


_ENV = ImmutableSandboxedEnvironment(
    undefined=jinja2.StrictUndefined,
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=False,
)


@dataclass(frozen=True)
class Template:
    """A compiled template; `where` is its config key, used in error messages."""

    source: str
    where: str
    allowed: frozenset[str]
    _compiled: jinja2.Template = field(repr=False, compare=False)

    def render(self, values: Mapping[str, object]) -> str:
        """The text for `values` (only the allowed ones are passed), stripped."""
        context = {k: v for k, v in values.items() if k in self.allowed}
        try:
            return self._compiled.render(context).strip()
        except Exception as e:
            raise TemplateRenderError(f"{self.where}: rendering failed: {_describe(e)}") from e


def compile_template(source: object, allowed: Set[str], where: str) -> Template:
    """Parse `source`; `ConfigError` for a non-string, a syntax error or a disallowed variable."""
    if not isinstance(source, str):
        raise ConfigError(f"{where}: must be a string, got {source!r}")
    try:
        ast = _ENV.parse(source)
    except jinja2.TemplateSyntaxError as e:
        raise ConfigError(f"{where}: template syntax error on line {e.lineno}: {e.message}") from e
    unknown = sorted(jinja2.meta.find_undeclared_variables(ast) - set(allowed))
    if unknown:
        raise ConfigError(
            f"{where}: unknown template variable(s) {', '.join(unknown)}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )
    return Template(source, where, frozenset(allowed), _ENV.from_string(ast))


def time_values(now: datetime, timezone: ZoneInfo) -> dict[str, object]:
    """The time variables for `now`, shown in `timezone`."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(f"naive datetime not allowed: {now!r}")
    local = now.astimezone(timezone)
    iso = local.isocalendar()
    return {
        "date": f"{local:%d.%m.%Y}",
        "now": local,
        "iso_week": f"{iso.week:02d}",
        "iso_year": iso.year,
        "year": local.year,
        "month": f"{local.month:02d}",
        "day": f"{local.day:02d}",
    }


def template_values(
    now: datetime, timezone: ZoneInfo, *, file_name: str, pages: int, note: str = ""
) -> dict[str, object]:
    """The shared variables for `now` (shown in `timezone`) and one PDF."""
    return time_values(now, timezone) | {"file_name": file_name, "pages": pages, "note": note}


def example_values(timezone: ZoneInfo, now: datetime | None = None) -> dict[str, object]:
    """Realistic values for previews and load checks: `now` (or a fixed date) plus examples.

    Holds every variable but the stamp's `page` and `caption`; each template takes its own.
    """
    moment = now or datetime(*EXAMPLE_MOMENT, tzinfo=timezone)
    values = template_values(
        moment, timezone, file_name=EXAMPLE_FILE_NAME, pages=EXAMPLE_PAGES, note=EXAMPLE_NOTE
    )
    return values | {
        "step": EXAMPLE_STEP,
        "error": EXAMPLE_ERROR,
        "original_name": EXAMPLE_ORIGINAL_NAME,
        "ext": EXAMPLE_EXT,
        "remaining": EXAMPLE_REMAINING,
        "count": EXAMPLE_COUNT,
        "size": EXAMPLE_SIZE,
        "limit": EXAMPLE_LIMIT,
        "version": EXAMPLE_VERSION,
    }


def ingest_name_values(now: datetime, timezone: ZoneInfo, file_name: str) -> dict[str, object]:
    """The variables of `ingest.name` for the PDF called `file_name` (a name, no folder)."""
    path = PurePosixPath(file_name)
    return time_values(now, timezone) | {
        "original_name": path.stem,
        "ext": path.suffix.lower() or DEFAULT_EXT,
    }


def check_file_name(name: str, where: str) -> str:
    """`name` if it is a plain file name (not empty, no `/`, not `.` or `..`), else
    `TemplateRenderError`."""
    if not name or "/" in name or "\0" in name or name in {".", ".."}:
        raise TemplateRenderError(f"{where}: {name!r} is not a plain file name (no folders)")
    return name


def caption_length(text: str) -> int:
    """Length as Telegram counts it: UTF-16 code units (an emoji can count as two)."""
    return len(text.encode("utf-16-le")) // 2


def check_caption(text: str, where: str) -> str:
    """`text` if it fits a Telegram caption, else `TemplateRenderError`."""
    length = caption_length(text)
    if length > CAPTION_LIMIT:
        raise TemplateRenderError(
            f"{where}: the text is {length} characters long; "
            f"a Telegram caption allows at most {CAPTION_LIMIT}"
        )
    return text


def check_text(text: str, where: str) -> str:
    """`text` if it fits a Telegram text message, else `TemplateRenderError`."""
    length = caption_length(text)
    if length > TEXT_LIMIT:
        raise TemplateRenderError(
            f"{where}: the text is {length} characters long; "
            f"a Telegram message allows at most {TEXT_LIMIT}"
        )
    return text


def german_duration(duration: timedelta) -> str:
    """`duration` as German text for a message: `6 Stunden`, `1 Stunde 30 Minuten`, `45 Minuten`.

    Rounded to a quarter of an hour from one hour on (a reminder sent a tick late still says
    `6 Stunden`), else to the minute; never less than `1 Minute`.
    """
    minutes = max(round(duration.total_seconds() / 60), 1)
    if minutes >= 60:
        minutes = round(minutes / 15) * 15
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} Stunde" if hours == 1 else f"{hours} Stunden")
    if minutes:
        parts.append(f"{minutes} Minute" if minutes == 1 else f"{minutes} Minuten")
    return " ".join(parts)


def _describe(e: Exception) -> str:
    return f"{type(e).__name__}: {e}"


__all__ = [
    "BOT_VARIABLES",
    "CAPTION_LIMIT",
    "CHECK_ASKED_VARIABLES",
    "ERROR_ONLY",
    "ERROR_VARIABLES",
    "EXAMPLE_COUNT",
    "EXAMPLE_ERROR",
    "EXAMPLE_EXT",
    "EXAMPLE_FILE_NAME",
    "EXAMPLE_LIMIT",
    "EXAMPLE_MOMENT",
    "EXAMPLE_NOTE",
    "EXAMPLE_ORIGINAL_NAME",
    "EXAMPLE_PAGE",
    "EXAMPLE_PAGES",
    "EXAMPLE_REMAINING",
    "EXAMPLE_SIZE",
    "EXAMPLE_STEP",
    "EXAMPLE_VERSION",
    "FILE_VARIABLES",
    "INGEST_NAME_VARIABLES",
    "INGEST_ONLY",
    "MESSAGE_VARIABLES",
    "NOTE_QUESTION_VARIABLES",
    "NOTE_REMINDER_VARIABLES",
    "NOTICE_VARIABLES",
    "PDF_TOO_LARGE_VARIABLES",
    "STAMP_ONLY",
    "STAMP_VARIABLES",
    "TEXT_LIMIT",
    "TIME_VARIABLES",
    "VARIABLES",
    "VERSION_VARIABLES",
    "Template",
    "TemplateRenderError",
    "caption_length",
    "check_caption",
    "check_file_name",
    "check_text",
    "compile_template",
    "example_values",
    "german_duration",
    "ingest_name_values",
    "template_values",
    "time_values",
]
