"""Jinja2 text templates: one shared variable table, a sandboxed environment, load-time checks.

Every template is compiled when the config loads. `compile_template` rejects a syntax error and
any variable outside the template's allowed set, so a typo fails at startup, not on Monday. Each
template draws its allowed set from the one table `VARIABLES`: the message gets the shared ones
(`MESSAGE_VARIABLES`); the stamp also gets `page` and `caption` (`STAMP_VARIABLES`). The table is
documented in `docs/reference/templates.md`.
"""

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import jinja2
import jinja2.meta
from jinja2.sandbox import ImmutableSandboxedEnvironment

from kita_service.errors import ConfigError

# Telegram's caption limit (after entity parsing; kita-service sends plain text).
CAPTION_LIMIT = 1024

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
}

# Realistic values for previews and the load-time length check. The fixed moment has a
# two-digit day and month, so its date is never shorter than a real one.
EXAMPLE_MOMENT = (2026, 12, 14, 18, 0)
EXAMPLE_FILE_NAME = "Wochenplan KW51"
EXAMPLE_PAGES = 4
EXAMPLE_NOTE = "Sommerfest"
EXAMPLE_PAGE = 1

STAMP_ONLY: frozenset[str] = frozenset({"page", "caption"})
MESSAGE_VARIABLES: frozenset[str] = frozenset(VARIABLES) - STAMP_ONLY
STAMP_VARIABLES: frozenset[str] = frozenset(VARIABLES)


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


def template_values(
    now: datetime, timezone: ZoneInfo, *, file_name: str, pages: int, note: str = ""
) -> dict[str, object]:
    """The shared variables for `now` (shown in `timezone`) and one PDF."""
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
        "file_name": file_name,
        "pages": pages,
        "note": note,
    }


def example_values(timezone: ZoneInfo, now: datetime | None = None) -> dict[str, object]:
    """Realistic values for previews and load checks: `now` (or a fixed date) plus examples."""
    moment = now or datetime(*EXAMPLE_MOMENT, tzinfo=timezone)
    return template_values(
        moment, timezone, file_name=EXAMPLE_FILE_NAME, pages=EXAMPLE_PAGES, note=EXAMPLE_NOTE
    )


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


def _describe(e: Exception) -> str:
    return f"{type(e).__name__}: {e}"


__all__ = [
    "CAPTION_LIMIT",
    "EXAMPLE_FILE_NAME",
    "EXAMPLE_MOMENT",
    "EXAMPLE_NOTE",
    "EXAMPLE_PAGE",
    "EXAMPLE_PAGES",
    "MESSAGE_VARIABLES",
    "STAMP_ONLY",
    "STAMP_VARIABLES",
    "VARIABLES",
    "Template",
    "TemplateRenderError",
    "caption_length",
    "check_caption",
    "compile_template",
    "example_values",
    "template_values",
]
