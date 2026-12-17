"""Settings: a TOML config file (behaviour) plus env vars (deployment values).

Everything is validated at load time, so a bad config fails on startup instead of on Monday at
18:00. All settings objects are frozen.
"""

import re
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kita_service.errors import ConfigError
from kita_service.stamp import Pages, Position, StampStyle, check_font, parse_color
from kita_service.templates import (
    BOT_VARIABLES,
    CAPTION_LIMIT,
    CHECK_ASKED_VARIABLES,
    ERROR_VARIABLES,
    EXAMPLE_PAGE,
    INGEST_NAME_VARIABLES,
    MESSAGE_VARIABLES,
    NOTE_QUESTION_VARIABLES,
    NOTE_REMINDER_VARIABLES,
    NOTICE_VARIABLES,
    PDF_TOO_LARGE_VARIABLES,
    STAMP_VARIABLES,
    VERSION_VARIABLES,
    Template,
    TemplateRenderError,
    caption_length,
    check_caption,
    check_file_name,
    check_text,
    compile_template,
    example_values,
)

DEFAULT_CONFIG_PATH = "config.toml"
DEFAULT_DB_PATH = "kita-service.db"
DEFAULT_TIMEZONE = "Europe/Berlin"
DEFAULT_LOG_LEVEL = "INFO"
DPI_RANGE = (72, 300)
JPEG_QUALITY_RANGE = (1, 100)
MAX_AGE_DAYS_RANGE = (0, 3650)
DEFAULT_MESSAGE_TEMPLATE = "KW {{ iso_week }}/{{ iso_year }}{% if note %} {{ note }}{% endif %}"
DEFAULT_STAMP_TEXT = "{{ caption }}"
DEFAULT_STAMP_COLOR = "#000000"
DEFAULT_STAMP_BACKGROUND = "#ffffffcc"
STAMP_FONT_SIZE_RANGE = (0.005, 0.5)
STAMP_MARGIN_RANGE = (0.0, 0.25)
DEFAULT_ERROR_TEMPLATE = "⚠️ kita-service: {{ step }} failed — {{ error }}"
DEFAULT_NOTHING_NEW = "Diese Woche keine neue PDF gefunden."
DEFAULT_PDF_TOO_LARGE = (
    "{{ file_name }} ist {{ size }} groß – Telegram erlaubt höchstens {{ limit }}. "
    "Der Beitrag wurde ohne PDF gesendet."
)
DEFAULT_INGEST_NAME = "{{ iso_year }}-KW{{ iso_week }}_{{ original_name }}{{ ext }}"
DEFAULT_BOT_HELP = "\n".join(
    [
        "Schick mir eine PDF als Datei mit der Bildunterschrift /ingest. Ich lege sie im Ordner "
        "ab und schicke dir den Beitrag zum Weiterleiten zurück.",
        "",
        "/ingest Sommerfest – hängt den Text an die Nachricht an.",
        "/ingest force – schickt eine PDF noch einmal, die schon gesendet wurde.",
        "Du kannst auch mit /ingest auf eine PDF im Chat antworten.",
        "Antworte mit /ingest force auf meine Frage oder einen Beitrag zu einer Datei im Ordner, "
        "um sie noch einmal zu schicken – auch PDFs über 20 MB.",
        "",
        "/check – prüft den Ordner jetzt auf neue PDFs (zum Beispiel eine PDF, die du selbst in "
        "den Ordner gelegt hast).",
        "",
        "Zu jeder neuen PDF im Ordner – bei /check und bei der wöchentlichen Prüfung – frage ich "
        "dich zuerst nach einer Notiz: Antworte auf die Frage mit dem Text, oder tippe auf „Ohne "
        "Notiz“. Danach schicke ich dir den Beitrag.",
        "",
        "/version – zeigt die laufende Version.",
    ]
)
DEFAULT_BOT_RECEIVED = "PDF erhalten, wird hochgeladen …"
DEFAULT_BOT_ALREADY_SENT = (
    "Diese PDF wurde schon am {{ date }} gesendet. Mit /ingest force schicke ich sie noch einmal."
)
DEFAULT_BOT_NOT_A_PDF = (
    "Bitte schick eine PDF als Datei mit der Bildunterschrift /ingest, "
    "oder antworte mit /ingest auf eine PDF im Chat."
)
DEFAULT_BOT_TOO_LARGE = (
    "Die Datei ist größer als 20 MB. So große Dateien kann ein Bot nicht herunterladen: "
    "Bitte lege sie auf anderem Weg in den Ordner."
)
DEFAULT_BOT_CHECK_STARTED = "Suche nach neuen Dateien …"
DEFAULT_BOT_CHECK_NOTHING_NEW = "Keine neuen Dateien."
DEFAULT_BOT_CHECK_ASKED = (
    "{% if count == 1 %}Eine neue Datei gefunden. Der Beitrag kommt, sobald du die Frage dazu "
    "beantwortet hast.{% else %}{{ count }} neue Dateien gefunden. Die Beiträge kommen, sobald du "
    "die Fragen dazu beantwortet hast.{% endif %}"
)
DEFAULT_BOT_VERSION = "kita-service {{ version }}"
DEFAULT_BOT_NOTE_QUESTION = (
    "Neue Datei: {{ file_name }} ({{ pages }} Seiten). Antworte auf diese Nachricht mit einer "
    "Notiz, oder tippe auf „Ohne Notiz“."
)
DEFAULT_BOT_NO_NOTE_BUTTON = "Ohne Notiz"
DEFAULT_BOT_NO_NOTE_TOAST = "Wird ohne Notiz gesendet."
DEFAULT_BOT_NOTE_REMINDER = (
    "Noch keine Antwort – ohne Notiz wird die Datei in {{ remaining }} gesendet."
)
DEFAULT_BOT_NOTE_TOO_LATE = "Diese Datei wurde schon gesendet."
DEFAULT_BOT_NOTE_RETRY = "Der Beitrag ist noch nicht raus – ich versuche es jetzt noch einmal."
DEFAULT_BOT_FILE_GONE = "Die Datei ist nicht mehr im Ordner."
DEFAULT_BOT_RESEND_RECEIVED = "Wird erneut gesendet …"
BOT_TEXTS = {
    "help": DEFAULT_BOT_HELP,
    "received": DEFAULT_BOT_RECEIVED,
    "already_sent": DEFAULT_BOT_ALREADY_SENT,
    "not_a_pdf": DEFAULT_BOT_NOT_A_PDF,
    "too_large": DEFAULT_BOT_TOO_LARGE,
    "check_started": DEFAULT_BOT_CHECK_STARTED,
    "check_nothing_new": DEFAULT_BOT_CHECK_NOTHING_NEW,
    "check_asked": DEFAULT_BOT_CHECK_ASKED,
    "version": DEFAULT_BOT_VERSION,
    "note_question": DEFAULT_BOT_NOTE_QUESTION,
    "no_note_button": DEFAULT_BOT_NO_NOTE_BUTTON,
    "no_note_toast": DEFAULT_BOT_NO_NOTE_TOAST,
    "note_reminder": DEFAULT_BOT_NOTE_REMINDER,
    "note_too_late": DEFAULT_BOT_NOTE_TOO_LATE,
    "note_retry": DEFAULT_BOT_NOTE_RETRY,
    "file_gone": DEFAULT_BOT_FILE_GONE,
    "resend_received": DEFAULT_BOT_RESEND_RECEIVED,
}
"""The bot's texts: config key -> default text. Each is a template with `BOT_VARIABLES`, unless
`BOT_TEXT_VARIABLES` names other ones."""
BOT_TEXT_VARIABLES: Mapping[str, frozenset[str]] = {
    "check_asked": CHECK_ASKED_VARIABLES,
    "note_question": NOTE_QUESTION_VARIABLES,
    "note_reminder": NOTE_REMINDER_VARIABLES,
    "version": VERSION_VARIABLES,
}
"""The variables of the bot's texts that have more than the time variables."""
BOT_TEXT_LIMITS: Mapping[str, int] = {"note_question": CAPTION_LIMIT, "no_note_toast": 200}
"""Texts with a lower limit than a message's 4096 characters: a caption, a callback toast."""
BOT_TEXTS_REQUIRED = frozenset({"note_question", "no_note_button"})
"""Texts that must not be empty: the question and its button."""
DEFAULT_NOTE_REMINDER_AFTER = timedelta(hours=6)
DEFAULT_NOTE_TIMEOUT = timedelta(hours=12)
POLL_TIMEOUT_RANGE = (timedelta(seconds=1), timedelta(minutes=5))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DEFAULT_HEALTH_PORT = 8081
MAX_CATCH_UP = timedelta(days=7)
TICK_RANGE = (timedelta(seconds=1), timedelta(hours=1))


@dataclass(frozen=True)
class RenderConfig:
    """How PDF pages become images."""

    dpi: int = 150
    jpeg_quality: int = 90


@dataclass(frozen=True)
class SourceConfig:
    """Which files in the remote folder a run considers."""

    pattern: str = "*.pdf"
    max_age_days: int = 14


def _default_message_template() -> Template:
    return compile_template(DEFAULT_MESSAGE_TEMPLATE, MESSAGE_VARIABLES, "message.template")


@dataclass(frozen=True)
class MessageConfig:
    """The text of the post: the caption of the first page image."""

    template: Template = field(default_factory=_default_message_template)


def _default_stamp_text() -> Template:
    return compile_template(DEFAULT_STAMP_TEXT, STAMP_VARIABLES, "stamp.text")


@dataclass(frozen=True)
class StampConfig:
    """The optional text drawn onto the page images; off by default."""

    enabled: bool = False
    text: Template = field(default_factory=_default_stamp_text)
    pages: Pages = Pages.FIRST
    style: StampStyle = field(default_factory=StampStyle)


def _default_error_template() -> Template:
    return compile_template(DEFAULT_ERROR_TEMPLATE, ERROR_VARIABLES, "errors.template")


@dataclass(frozen=True)
class ErrorsConfig:
    """The error message sent to the chat when a step fails."""

    template: Template = field(default_factory=_default_error_template)


def _default_nothing_new() -> Template:
    return compile_template(DEFAULT_NOTHING_NEW, NOTICE_VARIABLES, "notices.nothing_new")


def _default_pdf_too_large() -> Template:
    return compile_template(DEFAULT_PDF_TOO_LARGE, PDF_TOO_LARGE_VARIABLES, "notices.pdf_too_large")


@dataclass(frozen=True)
class NoticesConfig:
    """Short notices to the chat that are not errors."""

    nothing_new: Template = field(default_factory=_default_nothing_new)
    pdf_too_large: Template = field(default_factory=_default_pdf_too_large)
    """Sent after a post whose PDF was left out for being over Telegram's document limit."""


def _default_ingest_name() -> Template:
    return compile_template(DEFAULT_INGEST_NAME, INGEST_NAME_VARIABLES, "ingest.name")


@dataclass(frozen=True)
class IngestConfig:
    """How an ingested PDF is stored in the base folder."""

    name: Template = field(default_factory=_default_ingest_name)
    """The file name it is uploaded under; a counter is added on a clash."""


class PdfTooLarge(StrEnum):
    """What a post does with a PDF over Telegram's document limit."""

    SKIP = "skip"
    """Send the post without the PDF, then the notice `notices.pdf_too_large`."""
    FAIL = "fail"
    """Send nothing; the post fails (and is retried) like any other failed send."""


@dataclass(frozen=True)
class TelegramConfig:
    """What a post contains besides the page images."""

    send_pdf: bool = True
    pdf_too_large: PdfTooLarge = PdfTooLarge.SKIP


@dataclass(frozen=True)
class ScheduleConfig:
    """When the weekly folder check runs: a weekly slot, a catch-up window and the loop tick."""

    weekday: int = 7
    """ISO weekday of the slot: 1 Monday … 7 Sunday."""
    at: time = field(default_factory=lambda: time(18, 0))
    """Wall-clock time of the slot, in the config timezone."""
    catch_up: timedelta = timedelta(hours=48)
    """How long after the slot a check that has not completed is still run."""
    retry_interval: timedelta = timedelta(minutes=30)
    """How long after a failed attempt the check is tried again."""
    tick: timedelta = timedelta(seconds=60)
    """How often the reconcile loop looks at what is due."""

    @property
    def weekday_name(self) -> str:
        return WEEKDAYS[self.weekday - 1]


def bot_text_variables(key: str) -> frozenset[str]:
    """The variables the bot's text `key` may use."""
    return BOT_TEXT_VARIABLES.get(key, BOT_VARIABLES)


def _bot_text(key: str) -> Callable[[], Template]:
    return lambda: compile_template(BOT_TEXTS[key], bot_text_variables(key), f"bot.{key}")


@dataclass(frozen=True)
class BotConfig:
    """The Telegram bot that reads the operator's commands (`/ingest`, `/check`, `/version`,
    `/help`) in `run`,
    and asks for a note before the folder check posts a file.

    Every answer is a template with the time variables (some with more); an empty one sends
    nothing.
    """

    enabled: bool = True
    poll_timeout: timedelta = timedelta(seconds=50)
    """How long one `getUpdates` request waits for a message (long polling)."""
    ask_for_note: bool = True
    """Ask for a note before posting a file the folder check found (only while the bot runs)."""
    note_reminder_after: timedelta = DEFAULT_NOTE_REMINDER_AFTER
    """When, after the question, one reminder is sent if it has no answer."""
    note_timeout: timedelta = DEFAULT_NOTE_TIMEOUT
    """When, after the question, the file is posted without a note if it has no answer."""
    help: Template = field(default_factory=_bot_text("help"))
    """The answer to `/start` and `/help`."""
    received: Template = field(default_factory=_bot_text("received"))
    """The first answer to an `/ingest` with a PDF, before the upload."""
    already_sent: Template = field(default_factory=_bot_text("already_sent"))
    """The answer when the PDF was posted before; its time variables are that post's."""
    not_a_pdf: Template = field(default_factory=_bot_text("not_a_pdf"))
    """The answer to an `/ingest` without a PDF."""
    too_large: Template = field(default_factory=_bot_text("too_large"))
    """The answer to an `/ingest` with a PDF over the Bot API's 20 MB download limit."""
    check_started: Template = field(default_factory=_bot_text("check_started"))
    """The first answer to a `/check`, sent at once, before the check (and before waiting for a
    running job)."""
    check_nothing_new: Template = field(default_factory=_bot_text("check_nothing_new"))
    """The answer to a `/check` that posted nothing and asked about nothing."""
    check_asked: Template = field(default_factory=_bot_text("check_asked"))
    """The answer to a `/check` that asked about new files (`count`)."""
    version: Template = field(default_factory=_bot_text("version"))
    """The answer to `/version` (`version`)."""
    note_question: Template = field(default_factory=_bot_text("note_question"))
    """The caption of the question for a note (page 1 as a photo)."""
    no_note_button: Template = field(default_factory=_bot_text("no_note_button"))
    """The text of the question's button for "no note"."""
    no_note_toast: Template = field(default_factory=_bot_text("no_note_toast"))
    """The short notice Telegram shows when the button is tapped."""
    note_reminder: Template = field(default_factory=_bot_text("note_reminder"))
    """The reminder to a question without an answer (`remaining`)."""
    note_too_late: Template = field(default_factory=_bot_text("note_too_late"))
    """The answer to an answer for a question whose file was already posted."""
    note_retry: Template = field(default_factory=_bot_text("note_retry"))
    """The answer to an answer for a question that was answered before but whose post is not out
    yet (it failed): the post is tried again at once."""
    resend_received: Template = field(default_factory=_bot_text("resend_received"))
    """The first answer to `/ingest` as a reply to the bot's message about a file, before the
    file is posted again from the folder."""
    file_gone: Template = field(default_factory=_bot_text("file_gone"))
    """The answer to `/ingest` as a reply to the bot's message about a file that is neither kept
    nor in the folder any more."""

    def text(self, key: str) -> Template:
        """The template of the answer `key` (a key of `BOT_TEXTS`)."""
        template = getattr(self, key)
        assert isinstance(template, Template)
        return template


@dataclass(frozen=True)
class Config:
    """The whole config file."""

    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(DEFAULT_TIMEZONE))
    render: RenderConfig = field(default_factory=RenderConfig)
    source: SourceConfig = field(default_factory=SourceConfig)
    message: MessageConfig = field(default_factory=MessageConfig)
    stamp: StampConfig = field(default_factory=StampConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    errors: ErrorsConfig = field(default_factory=ErrorsConfig)
    notices: NoticesConfig = field(default_factory=NoticesConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    ingest: IngestConfig = field(default_factory=IngestConfig)
    bot: BotConfig = field(default_factory=BotConfig)


@dataclass(frozen=True)
class RcloneLocation:
    """Where the PDFs live: an rclone remote and a base folder on it (env vars)."""

    remote: str
    path: str


@dataclass(frozen=True)
class TelegramSettings:
    """The bot and the chat it sends to (env vars). The token never appears in `repr`."""

    token: str = field(repr=False)
    chat_id: str


_TOKEN = re.compile(r"\d+:[A-Za-z0-9_-]+")
_CHAT_ID = re.compile(r"-?\d+|@[A-Za-z0-9_]{5,}")


def config_path(environ: Mapping[str, str]) -> Path:
    """The config file: `KITA_CONFIG`, else `config.toml` in the working directory."""
    return Path(environ.get("KITA_CONFIG", "").strip() or DEFAULT_CONFIG_PATH)


def load_config(path: Path) -> Config:
    """Read and validate the TOML file at `path`."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"config file not found: {path} (copy config.example.toml to {path}, "
            "or set KITA_CONFIG)"
        ) from None
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from e
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"invalid TOML in {path}: {e}") from e
    return parse_config(data)


def parse_config(data: Mapping[str, Any]) -> Config:
    """Validate the parsed TOML `data`; missing keys take their defaults."""
    _reject_unknown(
        data,
        {
            "timezone",
            "render",
            "source",
            "message",
            "stamp",
            "telegram",
            "errors",
            "notices",
            "schedule",
            "ingest",
            "bot",
        },
        "config",
    )
    timezone = _timezone(data.get("timezone", DEFAULT_TIMEZONE))
    message = _message(_table(data.get("message"), "message"), timezone)
    return Config(
        timezone=timezone,
        render=_render(_table(data.get("render"), "render")),
        source=_source(_table(data.get("source"), "source")),
        message=message,
        stamp=_stamp(_table(data.get("stamp"), "stamp"), timezone, message),
        telegram=_telegram(_table(data.get("telegram"), "telegram")),
        errors=ErrorsConfig(
            template=_text_template(
                _table(data.get("errors"), "errors"),
                "template",
                DEFAULT_ERROR_TEMPLATE,
                ERROR_VARIABLES,
                "errors",
                timezone,
            )
        ),
        notices=_notices(_table(data.get("notices"), "notices"), timezone),
        schedule=_schedule(_table(data.get("schedule"), "schedule")),
        ingest=_ingest(_table(data.get("ingest"), "ingest"), timezone),
        bot=_bot(_table(data.get("bot"), "bot"), timezone),
    )


def _timezone(raw: object) -> ZoneInfo:
    if not isinstance(raw, str):
        raise ConfigError(f"timezone: must be a string, got {raw!r}")
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError, ValueError, OSError:
        raise ConfigError(f"timezone: unknown timezone {raw!r}") from None


def _render(table: Mapping[str, Any]) -> RenderConfig:
    _reject_unknown(table, {"dpi", "jpeg_quality"}, "render")
    defaults = RenderConfig()
    return RenderConfig(
        dpi=_int_in_range(table.get("dpi", defaults.dpi), "render.dpi", *DPI_RANGE),
        jpeg_quality=_int_in_range(
            table.get("jpeg_quality", defaults.jpeg_quality),
            "render.jpeg_quality",
            *JPEG_QUALITY_RANGE,
        ),
    )


def _source(table: Mapping[str, Any]) -> SourceConfig:
    _reject_unknown(table, {"pattern", "max_age_days"}, "source")
    defaults = SourceConfig()
    pattern = table.get("pattern", defaults.pattern)
    if not isinstance(pattern, str) or not pattern.strip():
        raise ConfigError(f"source.pattern: must be a non-empty string, got {pattern!r}")
    if "/" in pattern:
        raise ConfigError(f"source.pattern: matches file names only, no '/' allowed: {pattern!r}")
    return SourceConfig(
        pattern=pattern,
        max_age_days=_int_in_range(
            table.get("max_age_days", defaults.max_age_days),
            "source.max_age_days",
            *MAX_AGE_DAYS_RANGE,
        ),
    )


def _message(table: Mapping[str, Any], timezone: ZoneInfo) -> MessageConfig:
    _reject_unknown(table, {"template"}, "message")
    where = "message.template"
    template = compile_template(
        table.get("template", DEFAULT_MESSAGE_TEMPLATE), MESSAGE_VARIABLES, where
    )
    # Render once with example values, so a template that fails or is already too long for a
    # Telegram caption is a config error now, not a failed run later.
    try:
        check_caption(template.render(example_values(timezone)), where)
    except TemplateRenderError as e:
        raise ConfigError(f"{e} (with example values)") from e
    return MessageConfig(template=template)


def _ingest(table: Mapping[str, Any], timezone: ZoneInfo) -> IngestConfig:
    _reject_unknown(table, {"name"}, "ingest")
    where = "ingest.name"
    name = compile_template(table.get("name", DEFAULT_INGEST_NAME), INGEST_NAME_VARIABLES, where)
    # Render once with example values: a template that fails, or gives no plain file name
    # (empty, or with a folder in it), is a config error now, not a failed /ingest later.
    try:
        check_file_name(name.render(example_values(timezone)), where)
    except TemplateRenderError as e:
        raise ConfigError(f"{e} (with example values)") from e
    return IngestConfig(name=name)


def _notices(table: Mapping[str, Any], timezone: ZoneInfo) -> NoticesConfig:
    _reject_unknown(table, {"nothing_new", "pdf_too_large"}, "notices")
    return NoticesConfig(
        nothing_new=_text_template(
            table,
            "nothing_new",
            DEFAULT_NOTHING_NEW,
            NOTICE_VARIABLES,
            "notices",
            timezone,
            only_key=False,
        ),
        pdf_too_large=_text_template(
            table,
            "pdf_too_large",
            DEFAULT_PDF_TOO_LARGE,
            PDF_TOO_LARGE_VARIABLES,
            "notices",
            timezone,
            only_key=False,
        ),
    )


def _text_template(
    table: Mapping[str, Any],
    key: str,
    default: str,
    allowed: frozenset[str],
    where: str,
    timezone: ZoneInfo,
    *,
    only_key: bool = True,
) -> Template:
    """The template of a text message at `where.key`, checked with the example values.

    `only_key`: `key` is the table's only allowed key.
    """
    if only_key:
        _reject_unknown(table, {key}, where)
    template = compile_template(table.get(key, default), allowed, f"{where}.{key}")
    try:
        check_text(template.render(example_values(timezone)), template.where)
    except TemplateRenderError as e:
        raise ConfigError(f"{e} (with example values)") from e
    return template


def _bot(table: Mapping[str, Any], timezone: ZoneInfo) -> BotConfig:
    _reject_unknown(
        table,
        {
            "enabled",
            "poll_timeout",
            "ask_for_note",
            "note_reminder_after",
            "note_timeout",
            *BOT_TEXTS,
        },
        "bot",
    )
    defaults = BotConfig()
    enabled = _bool(table.get("enabled", defaults.enabled), "bot.enabled")
    poll_timeout = parse_duration(
        table.get("poll_timeout", format_duration(defaults.poll_timeout)), "bot.poll_timeout"
    )
    low, high = POLL_TIMEOUT_RANGE
    if not low <= poll_timeout <= high:
        raise ConfigError(
            f"bot.poll_timeout: must be between {format_duration(low)} and "
            f"{format_duration(high)}, got {format_duration(poll_timeout)}"
        )
    ask_for_note = _bool(table.get("ask_for_note", defaults.ask_for_note), "bot.ask_for_note")
    reminder_after = parse_duration(
        table.get("note_reminder_after", format_duration(defaults.note_reminder_after)),
        "bot.note_reminder_after",
    )
    if not reminder_after:
        raise ConfigError("bot.note_reminder_after: must be more than 0")
    timeout = parse_duration(
        table.get("note_timeout", format_duration(defaults.note_timeout)), "bot.note_timeout"
    )
    if timeout <= reminder_after:
        raise ConfigError(
            f"bot.note_timeout: must be longer than bot.note_reminder_after "
            f"({format_duration(reminder_after)}), got {format_duration(timeout)}"
        )
    texts = {
        key: _bot_text_template(table, key, default, timezone) for key, default in BOT_TEXTS.items()
    }
    return BotConfig(
        enabled=enabled,
        poll_timeout=poll_timeout,
        ask_for_note=ask_for_note,
        note_reminder_after=reminder_after,
        note_timeout=timeout,
        **texts,
    )


def _bot_text_template(
    table: Mapping[str, Any], key: str, default: str, timezone: ZoneInfo
) -> Template:
    """The bot's text `key`, checked with the example values against its own limits."""
    where = f"bot.{key}"
    template = compile_template(table.get(key, default), bot_text_variables(key), where)
    try:
        text = template.render(example_values(timezone))
    except TemplateRenderError as e:
        raise ConfigError(f"{e} (with example values)") from e
    limit = BOT_TEXT_LIMITS.get(key)
    if limit is None:
        try:
            check_text(text, where)
        except TemplateRenderError as e:
            raise ConfigError(f"{e} (with example values)") from e
    elif caption_length(text) > limit:
        raise ConfigError(
            f"{where}: the text is {caption_length(text)} characters long; at most {limit} "
            "are allowed here (with example values)"
        )
    if key in BOT_TEXTS_REQUIRED and not text:
        raise ConfigError(f"{where}: must not be empty")
    return template


def _bool(raw: object, where: str) -> bool:
    if not isinstance(raw, bool):
        raise ConfigError(f"{where}: must be true or false, got {raw!r}")
    return raw


def _stamp(table: Mapping[str, Any], timezone: ZoneInfo, message: MessageConfig) -> StampConfig:
    _reject_unknown(
        table,
        {
            "enabled",
            "text",
            "pages",
            "position",
            "font_size",
            "margin",
            "color",
            "background",
            "font",
        },
        "stamp",
    )
    enabled = table.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError(f"stamp.enabled: must be true or false, got {enabled!r}")
    text = compile_template(table.get("text", DEFAULT_STAMP_TEXT), STAMP_VARIABLES, "stamp.text")
    # Render once with example values (the caption is the example message), so a template that
    # fails on them is a config error now, whether or not the stamp is enabled.
    values = example_values(timezone)
    try:
        caption = message.template.render(values)
        text.render(values | {"page": EXAMPLE_PAGE, "caption": caption})
    except TemplateRenderError as e:
        raise ConfigError(f"{e} (with example values)") from e
    font = table.get("font")
    if font is not None:
        if not isinstance(font, str) or not font.strip():
            raise ConfigError(f"stamp.font: must be the path of a font file, got {font!r}")
        check_font(Path(font), "stamp.font")
    defaults = StampStyle()
    style = StampStyle(
        position=_choice(
            table.get("position", defaults.position.value), Position, "stamp.position"
        ),
        font_size=_fraction(
            table.get("font_size", defaults.font_size), "stamp.font_size", *STAMP_FONT_SIZE_RANGE
        ),
        margin=_fraction(table.get("margin", defaults.margin), "stamp.margin", *STAMP_MARGIN_RANGE),
        color=parse_color(table.get("color", DEFAULT_STAMP_COLOR), "stamp.color"),
        background=parse_color(
            table.get("background", DEFAULT_STAMP_BACKGROUND), "stamp.background"
        ),
        font=None if font is None else Path(font),
    )
    return StampConfig(
        enabled=enabled,
        text=text,
        pages=_choice(table.get("pages", Pages.FIRST.value), Pages, "stamp.pages"),
        style=style,
    )


_DURATION = re.compile(r"(?:\d+[dhms])+")
_DURATION_PART = re.compile(r"(\d+)([dhms])")
_UNITS = {
    "d": timedelta(days=1),
    "h": timedelta(hours=1),
    "m": timedelta(minutes=1),
    "s": timedelta(seconds=1),
}
_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")


def parse_duration(raw: object, where: str) -> timedelta:
    """A duration such as `"48h"`, `"30m"`, `"60s"`, `"2d"` or `"1h30m"`."""
    if not isinstance(raw, str) or not _DURATION.fullmatch(raw.strip()):
        raise ConfigError(
            f'{where}: must be a duration such as "48h", "30m", "60s" or "1h30m" '
            f"(units d, h, m, s), got {raw!r}"
        )
    return sum(
        (int(n) * _UNITS[unit] for n, unit in _DURATION_PART.findall(raw)), start=timedelta()
    )


def format_duration(duration: timedelta) -> str:
    """`duration` in hours, minutes and seconds: `48h`, `30m`, `1h30m`, `1m`, `0s`."""
    seconds = int(duration.total_seconds())
    parts = []
    for unit, size in (("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            parts.append(f"{seconds // size}{unit}")
            seconds %= size
    return "".join(parts) or "0s"


def _schedule(table: Mapping[str, Any]) -> ScheduleConfig:
    _reject_unknown(table, {"weekday", "time", "catch_up", "retry_interval", "tick"}, "schedule")
    defaults = ScheduleConfig()
    weekday = table.get("weekday", defaults.weekday_name)
    if not isinstance(weekday, str) or weekday.strip().lower() not in WEEKDAYS:
        raise ConfigError(
            f"schedule.weekday: must be one of {', '.join(WEEKDAYS)}; got {weekday!r}"
        )
    raw_time = table.get("time", f"{defaults.at:%H:%M}")
    match = _TIME.fullmatch(raw_time.strip()) if isinstance(raw_time, str) else None
    if match is None:
        raise ConfigError(f"schedule.time: must be HH:MM (00:00-23:59), got {raw_time!r}")
    catch_up = parse_duration(
        table.get("catch_up", format_duration(defaults.catch_up)), "schedule.catch_up"
    )
    if not timedelta() < catch_up < MAX_CATCH_UP:
        raise ConfigError(
            f"schedule.catch_up: must be more than 0 and less than 7 days (the next week's "
            f"check), got {format_duration(catch_up)}"
        )
    retry = parse_duration(
        table.get("retry_interval", format_duration(defaults.retry_interval)),
        "schedule.retry_interval",
    )
    if not retry:
        raise ConfigError("schedule.retry_interval: must be more than 0")
    tick = parse_duration(table.get("tick", format_duration(defaults.tick)), "schedule.tick")
    if not TICK_RANGE[0] <= tick <= TICK_RANGE[1]:
        raise ConfigError(f"schedule.tick: must be between 1s and 1h, got {format_duration(tick)}")
    return ScheduleConfig(
        weekday=WEEKDAYS.index(weekday.strip().lower()) + 1,
        at=time(int(match[1]), int(match[2])),
        catch_up=catch_up,
        retry_interval=retry,
        tick=tick,
    )


def _choice[E: (Pages, Position)](raw: object, kind: type[E], where: str) -> E:
    allowed = [member.value for member in kind]
    if not isinstance(raw, str) or raw not in allowed:
        raise ConfigError(f"{where}: must be one of {', '.join(allowed)}; got {raw!r}")
    return kind(raw)


def _fraction(raw: object, where: str, low: float, high: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise ConfigError(f"{where}: must be a number (a fraction of the page height), got {raw!r}")
    if not low <= raw <= high:
        raise ConfigError(f"{where}: must be between {low} and {high}, got {raw}")
    return float(raw)


def _telegram(table: Mapping[str, Any]) -> TelegramConfig:
    _reject_unknown(table, {"send_pdf", "pdf_too_large"}, "telegram")
    defaults = TelegramConfig()
    send_pdf = table.get("send_pdf", defaults.send_pdf)
    if not isinstance(send_pdf, bool):
        raise ConfigError(f"telegram.send_pdf: must be true or false, got {send_pdf!r}")
    pdf_too_large = table.get("pdf_too_large", defaults.pdf_too_large.value)
    allowed = [member.value for member in PdfTooLarge]
    if not isinstance(pdf_too_large, str) or pdf_too_large not in allowed:
        raise ConfigError(
            f"telegram.pdf_too_large: must be one of {', '.join(allowed)}; got {pdf_too_large!r}"
        )
    return TelegramConfig(send_pdf=send_pdf, pdf_too_large=PdfTooLarge(pdf_too_large))


def _int_in_range(raw: object, where: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigError(f"{where}: must be an integer, got {raw!r}")
    if not low <= raw <= high:
        raise ConfigError(f"{where}: must be between {low} and {high}, got {raw}")
    return raw


def _table(raw: object, where: str) -> Mapping[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{where}: must be a table, got {raw!r}")
    return raw


def _reject_unknown(table: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        keys = ", ".join(k if where == "config" else f"{where}.{k}" for k in unknown)
        raise ConfigError(f"{where}: unknown key(s) {keys}; allowed: {', '.join(sorted(allowed))}")


def log_level(environ: Mapping[str, str]) -> str:
    """The log level from `KITA_LOG_LEVEL` (default INFO); `ConfigError` if it is not one."""
    level = environ.get("KITA_LOG_LEVEL", "").strip().upper() or DEFAULT_LOG_LEVEL
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigError(
            f"KITA_LOG_LEVEL must be a log level (DEBUG, INFO, WARNING, ERROR), got {level!r}"
        )
    return level


def rclone_location(environ: Mapping[str, str]) -> RcloneLocation:
    """The remote from `KITA_RCLONE_REMOTE` (required) and the base folder `KITA_RCLONE_PATH`.

    The prefix is `KITA_`, not `RCLONE_`: rclone reads `RCLONE_*` variables as its own flags.
    """
    remote = environ.get("KITA_RCLONE_REMOTE", "").strip()
    if not remote:
        raise ConfigError(
            "KITA_RCLONE_REMOTE is not set (the rclone remote with the PDFs, e.g. 'pcloud:'); "
            "or pass --pdf PATH to use a local file"
        )
    return RcloneLocation(remote=remote, path=environ.get("KITA_RCLONE_PATH", "").strip())


def telegram_settings(environ: Mapping[str, str]) -> TelegramSettings:
    """The bot token and chat ID from `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (both required).

    Error messages never contain the token, not even a malformed one.
    """
    token = environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = environ.get("TELEGRAM_CHAT_ID", "").strip()
    missing = [
        name
        for name, value in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHAT_ID", chat_id))
        if not value
    ]
    if missing:
        raise ConfigError(
            f"{' and '.join(missing)} not set (needed to send; --dry-run works without them)"
        )
    if not _TOKEN.fullmatch(token):
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN does not look like a bot token (digits, ':', then letters, "
            "digits, '-' or '_', as @BotFather shows it)"
        )
    if not _CHAT_ID.fullmatch(chat_id):
        raise ConfigError(
            f"TELEGRAM_CHAT_ID must be a numeric chat ID (e.g. 123456789) or @channelname, "
            f"got {chat_id!r}"
        )
    return TelegramSettings(token=token, chat_id=chat_id)


def db_path(environ: Mapping[str, str]) -> Path:
    """The state database: `KITA_DB`, else `kita-service.db` in the working directory."""
    return Path(environ.get("KITA_DB", "").strip() or DEFAULT_DB_PATH)


def health_port(environ: Mapping[str, str]) -> int:
    """The port of the health endpoint: `KITA_HEALTH_PORT` (default 8081); 0 turns it off."""
    raw = environ.get("KITA_HEALTH_PORT", "").strip()
    if not raw:
        return DEFAULT_HEALTH_PORT
    if not raw.isdigit() or int(raw) > 65535:
        raise ConfigError(f"KITA_HEALTH_PORT must be a port number 0-65535 (0: off), got {raw!r}")
    return int(raw)


def work_dir(environ: Mapping[str, str]) -> Path:
    """Where fetched files go: `KITA_WORK_DIR`, else `kita-service/work` in the temp dir."""
    raw = environ.get("KITA_WORK_DIR", "").strip()
    return Path(raw) if raw else Path(tempfile.gettempdir()) / "kita-service" / "work"


__all__ = [
    "BOT_TEXTS",
    "BOT_TEXT_VARIABLES",
    "BotConfig",
    "Config",
    "ConfigError",
    "ErrorsConfig",
    "IngestConfig",
    "MessageConfig",
    "NoticesConfig",
    "PdfTooLarge",
    "RcloneLocation",
    "RenderConfig",
    "ScheduleConfig",
    "SourceConfig",
    "StampConfig",
    "TelegramConfig",
    "TelegramSettings",
    "bot_text_variables",
    "config_path",
    "db_path",
    "format_duration",
    "health_port",
    "load_config",
    "log_level",
    "parse_config",
    "parse_duration",
    "rclone_location",
    "telegram_settings",
    "work_dir",
]
