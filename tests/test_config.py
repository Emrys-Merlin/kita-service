from datetime import time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kita_service.config import (
    BOT_TEXTS,
    Config,
    ConfigError,
    PdfTooLarge,
    RcloneLocation,
    RenderConfig,
    ScheduleConfig,
    SourceConfig,
    TelegramConfig,
    TelegramSettings,
    config_path,
    format_duration,
    health_port,
    load_config,
    log_level,
    parse_config,
    parse_duration,
    rclone_location,
    telegram_settings,
    work_dir,
)
from kita_service.stamp import Pages, Position, StampStyle

ROOT = Path(__file__).parent.parent


def test_defaults() -> None:
    config = parse_config({})
    assert config == Config(
        timezone=ZoneInfo("Europe/Berlin"),
        render=RenderConfig(150, 90),
        source=SourceConfig("*.pdf", 14),
    )


def test_example_file_equals_defaults() -> None:
    assert load_config(ROOT / "config.example.toml") == parse_config({})


def test_values_override() -> None:
    config = parse_config({"timezone": "UTC", "render": {"dpi": 100, "jpeg_quality": 50}})
    assert config.timezone.key == "UTC"
    assert config.render == RenderConfig(100, 50)


@pytest.mark.parametrize(
    ("data", "key"),
    [({"render": {"dpii": 1}}, "render.dpii"), ({"foo": 1}, "foo")],
)
def test_unknown_key(data: dict, key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        parse_config(data)


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"render": {"dpi": "150"}}, "render.dpi"),
        ({"render": {"dpi": True}}, "render.dpi"),
        ({"render": {"jpeg_quality": 90.5}}, "render.jpeg_quality"),
        ({"render": "x"}, "render"),
        ({"timezone": 1}, "timezone"),
    ],
)
def test_wrong_type(data: dict, key: str) -> None:
    with pytest.raises(ConfigError, match=key):
        parse_config(data)


def test_bad_timezone() -> None:
    with pytest.raises(ConfigError, match="timezone: unknown timezone 'Mars/Base'"):
        parse_config({"timezone": "Mars/Base"})


@pytest.mark.parametrize(
    ("key", "value"),
    [("dpi", 71), ("dpi", 301), ("jpeg_quality", 0), ("jpeg_quality", 101)],
)
def test_out_of_range(key: str, value: int) -> None:
    with pytest.raises(ConfigError, match=f"render.{key}"):
        parse_config({"render": {key: value}})


@pytest.mark.parametrize(("key", "value"), [("dpi", 72), ("dpi", 300), ("jpeg_quality", 1)])
def test_range_edges(key: str, value: int) -> None:
    assert getattr(parse_config({"render": {key: value}}).render, key) == value


def test_missing_file_hint(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"config\.example\.toml") as e:
        load_config(tmp_path / "nope.toml")
    assert "nope.toml" in str(e.value)


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text("dpi = = 1")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path)


def test_unreadable_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path)  # a directory


def test_config_path() -> None:
    assert config_path({}) == Path("config.toml")
    assert config_path({"KITA_CONFIG": "/etc/k.toml"}) == Path("/etc/k.toml")


def test_log_level() -> None:
    assert log_level({}) == "INFO"
    assert log_level({"KITA_LOG_LEVEL": "debug"}) == "DEBUG"
    with pytest.raises(ConfigError, match="KITA_LOG_LEVEL"):
        log_level({"KITA_LOG_LEVEL": "loud"})


def test_source_values() -> None:
    config = parse_config({"source": {"pattern": "Wochenplan_*.pdf", "max_age_days": 0}})
    assert config.source == SourceConfig("Wochenplan_*.pdf", 0)


@pytest.mark.parametrize(
    ("source", "match"),
    [
        ({"rule": "newest"}, "source.rule"),
        ({"pattern": ""}, "source.pattern"),
        ({"pattern": 3}, "source.pattern"),
        ({"pattern": "sub/*.pdf"}, "source.pattern"),
        ({"max_age_days": -1}, "source.max_age_days"),
        ({"max_age_days": 4000}, "source.max_age_days"),
        ({"max_age_days": "7"}, "source.max_age_days"),
        ({"max_age_days": True}, "source.max_age_days"),
    ],
)
def test_source_invalid(source: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config({"source": source})


def test_source_not_a_table() -> None:
    with pytest.raises(ConfigError, match="source"):
        parse_config({"source": "newest"})


def test_rclone_location() -> None:
    env = {"KITA_RCLONE_REMOTE": " pcloud: ", "KITA_RCLONE_PATH": "Kita/Plan"}
    assert rclone_location(env) == RcloneLocation("pcloud:", "Kita/Plan")
    assert rclone_location({"KITA_RCLONE_REMOTE": "pcloud:"}).path == ""


@pytest.mark.parametrize("env", [{}, {"KITA_RCLONE_REMOTE": "  "}])
def test_rclone_remote_required(env: dict) -> None:
    with pytest.raises(ConfigError, match="KITA_RCLONE_REMOTE"):
        rclone_location(env)


def test_work_dir(tmp_path: Path) -> None:
    assert work_dir({"KITA_WORK_DIR": str(tmp_path)}) == tmp_path
    assert work_dir({}).parts[-2:] == ("kita-service", "work")


def test_telegram_send_pdf() -> None:
    assert parse_config({}).telegram == TelegramConfig(send_pdf=True)
    assert parse_config({"telegram": {"send_pdf": False}}).telegram == TelegramConfig(False)


def test_telegram_pdf_too_large() -> None:
    assert parse_config({}).telegram.pdf_too_large is PdfTooLarge.SKIP
    config = parse_config({"telegram": {"pdf_too_large": "fail"}})
    assert config.telegram.pdf_too_large is PdfTooLarge.FAIL


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"send_pdf": "no"}, "telegram.send_pdf: must be true or false"),
        ({"send_pdf": 0}, "telegram.send_pdf: must be true or false"),
        ({"pdf_too_large": "shrink"}, "telegram.pdf_too_large: must be one of skip, fail"),
        ({"pdf_too_large": True}, "telegram.pdf_too_large: must be one of skip, fail"),
        ({"chat_id": 1}, "telegram.chat_id"),
    ],
)
def test_telegram_invalid(table: dict[str, object], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config({"telegram": table})


TOKEN = "123456:SECRET-token_value"


@pytest.mark.parametrize("chat_id", ["123456789", "-1001234567890", "@my_channel"])
def test_telegram_settings(chat_id: str) -> None:
    settings = telegram_settings({"TELEGRAM_BOT_TOKEN": f" {TOKEN} ", "TELEGRAM_CHAT_ID": chat_id})
    assert settings == TelegramSettings(token=TOKEN, chat_id=chat_id)
    assert TOKEN not in repr(settings)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID not set"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": " "}, "TELEGRAM_CHAT_ID not set"),
        ({"TELEGRAM_BOT_TOKEN": "abc/def", "TELEGRAM_CHAT_ID": "1"}, "does not look like"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "me"}, "TELEGRAM_CHAT_ID must be"),
    ],
)
def test_telegram_settings_invalid(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as e:
        telegram_settings(env)
    assert TOKEN not in str(e.value)
    assert "abc/def" not in str(e.value)


def test_message_template_multiline() -> None:
    config = parse_config({"message": {"template": "KW {{ iso_week }}\n{{ file_name }}\n"}})
    assert config.message.template.source == "KW {{ iso_week }}\n{{ file_name }}\n"


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"message": {"template": "{{ date "}}, r"message\.template: template syntax error"),
        ({"message": {"template": "{{ foo }}"}}, r"message\.template: unknown template variable"),
        ({"message": {"template": "x" * 1025}}, r"message\.template: the text is 1025"),
        (
            {"message": {"template": "{% for _ in range(110) %}{{ note }}{% endfor %}"}},
            r"message\.template: the text is 1100 characters.*example values",
        ),
        ({"message": {"template": "{{ now.__class__ }}"}}, r"message\.template: .*SecurityError"),
        ({"message": {"text": "x"}}, r"message\.text"),
        ({"message": "x"}, r"message: must be a table"),
    ],
)
def test_message_template_errors(data: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config(data)


def test_stamp_defaults() -> None:
    stamp = parse_config({}).stamp
    assert stamp.enabled is False
    assert stamp.text.source == "{{ caption }}"
    assert stamp.pages is Pages.FIRST
    assert stamp.style == StampStyle(
        position=Position.TOP_RIGHT,
        font_size=0.025,
        margin=0.015,
        color=(0, 0, 0, 255),
        background=(255, 255, 255, 204),
        font=None,
    )


def test_stamp_values() -> None:
    stamp = parse_config(
        {
            "stamp": {
                "enabled": True,
                "text": "{{ date }} – Seite {{ page }}/{{ pages }} {{ caption }}",
                "pages": "all",
                "position": "bottom-center",
                "font_size": 0.04,
                "margin": 0,
                "color": "#ff0000",
                "background": "#00000080",
            }
        }
    ).stamp
    assert stamp.enabled
    assert stamp.pages is Pages.ALL
    assert stamp.style == StampStyle(
        Position.BOTTOM_CENTER, 0.04, 0.0, (255, 0, 0, 255), (0, 0, 0, 128), None
    )


@pytest.mark.parametrize(
    ("stamp", "match"),
    [
        ({"enabled": "yes"}, r"stamp\.enabled: must be true or false"),
        ({"text": "{{ date "}, r"stamp\.text: template syntax error on line 1"),
        ({"text": "{{ seite }}"}, r"stamp\.text: unknown template variable\(s\) seite"),
        ({"text": "{{ now.__class__ }}"}, r"stamp\.text: .*SecurityError"),
        ({"text": 5}, r"stamp\.text: must be a string"),
        ({"pages": "last"}, r"stamp\.pages: must be one of first, all"),
        ({"position": "middle"}, r"stamp\.position: must be one of top-left, .*bottom-right"),
        ({"position": "top_right"}, r"stamp\.position"),
        ({"font_size": 0}, r"stamp\.font_size: must be between 0\.005 and 0\.5"),
        ({"font_size": 30}, r"stamp\.font_size: must be between"),
        ({"font_size": "big"}, r"stamp\.font_size: must be a number"),
        ({"font_size": True}, r"stamp\.font_size: must be a number"),
        ({"margin": -0.1}, r"stamp\.margin: must be between 0\.0 and 0\.25"),
        ({"color": "black"}, r"stamp\.color: must be a colour as #rrggbb or #rrggbbaa"),
        ({"background": "#fff"}, r"stamp\.background: must be a colour"),
        ({"font": "/no/such/font.ttf"}, r"stamp\.font: cannot load font"),
        ({"font": ""}, r"stamp\.font: must be the path of a font file"),
        ({"size": 3}, r"stamp: unknown key\(s\) stamp\.size"),
    ],
)
def test_stamp_invalid(stamp: dict[str, object], match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config({"stamp": stamp})


def test_stamp_checked_while_disabled() -> None:
    with pytest.raises(ConfigError, match=r"stamp\.text"):
        parse_config({"stamp": {"enabled": False, "text": "{{ datum }}"}})


@pytest.mark.parametrize("variable", ["page", "caption"])
def test_stamp_only_variables_not_in_message(variable: str) -> None:
    with pytest.raises(
        ConfigError, match=rf"message\.template: unknown template variable.*{variable}"
    ):
        parse_config({"message": {"template": f"{{{{ {variable} }}}}"}})


def test_errors_and_notices_defaults() -> None:
    config = parse_config({})
    assert config.errors.template.source == "⚠️ kita-service: {{ step }} failed — {{ error }}"
    assert config.notices.nothing_new.source == "Diese Woche keine neue PDF gefunden."
    assert config.notices.pdf_too_large.source == (
        "{{ file_name }} ist {{ size }} groß – Telegram erlaubt höchstens {{ limit }}. "
        "Der Beitrag wurde ohne PDF gesendet."
    )


def test_errors_and_notices_values() -> None:
    config = parse_config(
        {
            "errors": {"template": "Fehler bei {{ step }} ({{ date }}): {{ error }}"},
            "notices": {
                "nothing_new": "KW {{ iso_week }}/{{ iso_year }}: nichts Neues",
                "pdf_too_large": "{{ file_name }} ({{ size }} > {{ limit }}) am {{ date }}",
            },
        }
    )
    assert config.errors.template.where == "errors.template"
    assert config.notices.nothing_new.where == "notices.nothing_new"
    assert config.notices.pdf_too_large.where == "notices.pdf_too_large"
    assert parse_config({"notices": {"pdf_too_large": ""}}).notices.pdf_too_large.source == ""


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"notices": {"nothing_new": "{{ file_name }}"}}, r"notices\.nothing_new: unknown"),
        ({"notices": {"nothing_new": "{{ step }}"}}, r"notices\.nothing_new: unknown"),
        ({"notices": {"nothing_new": "{% if %}"}}, r"notices\.nothing_new: template syntax"),
        ({"notices": {"nothing_new": 1}}, r"notices\.nothing_new: must be a string"),
        ({"notices": {"nothing": "x"}}, r"notices\.nothing"),
        ({"notices": {"pdf_too_large": "{{ pages }}"}}, r"notices\.pdf_too_large: unknown"),
        ({"notices": {"pdf_too_large": "{{ note }}"}}, r"notices\.pdf_too_large: unknown"),
        ({"notices": {"pdf_too_large": "{% if %}"}}, r"notices\.pdf_too_large: template syntax"),
        ({"notices": {"pdf_too_large": "x" * 4097}}, r"notices\.pdf_too_large: the text is 4097"),
        ({"notices": {"nothing_new": "{{ size }}"}}, r"notices\.nothing_new: unknown"),
        ({"errors": {"template": "{{ pages }}"}}, r"errors\.template: unknown"),
        ({"errors": {"template": "{{ caption }}"}}, r"errors\.template: unknown"),
        ({"errors": {"template": "x" * 4097}}, r"errors\.template: the text is 4097"),
        ({"errors": {"text": "x"}}, r"errors\.text"),
        ({"errors": "x"}, r"errors: must be a table"),
    ],
)
def test_errors_and_notices_invalid(data: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config(data)


def test_schedule_defaults() -> None:
    schedule = parse_config({}).schedule
    assert schedule == ScheduleConfig()
    assert (schedule.weekday, schedule.weekday_name, schedule.at) == (7, "sunday", time(18, 0))
    assert schedule.catch_up == timedelta(hours=48)
    assert schedule.retry_interval == timedelta(minutes=30)
    assert schedule.tick == timedelta(seconds=60)


def test_schedule_values() -> None:
    schedule = parse_config(
        {
            "schedule": {
                "weekday": " Monday ",
                "time": "07:05",
                "catch_up": "1d12h",
                "retry_interval": "1h30m",
                "tick": "10s",
            }
        }
    ).schedule
    assert schedule == ScheduleConfig(
        weekday=1,
        at=time(7, 5),
        catch_up=timedelta(hours=36),
        retry_interval=timedelta(minutes=90),
        tick=timedelta(seconds=10),
    )


@pytest.mark.parametrize(
    ("schedule", "match"),
    [
        ({"weekday": "mon"}, "schedule.weekday: must be one of monday"),
        ({"weekday": 1}, "schedule.weekday"),
        ({"time": "24:00"}, r"schedule.time: must be HH:MM"),
        ({"time": "7:00"}, r"schedule.time: must be HH:MM"),
        ({"time": 1800}, r"schedule.time"),
        ({"catch_up": "48"}, "schedule.catch_up: must be a duration"),
        ({"catch_up": "0h"}, "schedule.catch_up: must be more than 0 and less than 7 days"),
        ({"catch_up": "7d"}, "schedule.catch_up: must be more than 0 and less than 7 days"),
        ({"retry_interval": "0s"}, "schedule.retry_interval: must be more than 0"),
        ({"tick": "2h"}, "schedule.tick: must be between 1s and 1h"),
        ({"tick": "0s"}, "schedule.tick: must be between 1s and 1h"),
        ({"every": "week"}, "schedule: unknown key"),
    ],
)
def test_schedule_invalid(schedule: dict[str, object], match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config({"schedule": schedule})


def test_durations() -> None:
    assert parse_duration("2d3h4m5s", "x") == timedelta(days=2, hours=3, minutes=4, seconds=5)
    assert format_duration(timedelta(hours=48)) == "48h"
    assert format_duration(timedelta(minutes=90)) == "1h30m"
    assert format_duration(timedelta()) == "0s"


def test_health_port() -> None:
    assert health_port({}) == 8081
    assert health_port({"KITA_HEALTH_PORT": " 9000 "}) == 9000
    assert health_port({"KITA_HEALTH_PORT": "0"}) == 0
    for bad in ("-1", "65536", "http"):
        with pytest.raises(ConfigError, match="KITA_HEALTH_PORT"):
            health_port({"KITA_HEALTH_PORT": bad})


# --- [bot] ---------------------------------------------------------------------------------------


def test_bot_defaults() -> None:
    bot = parse_config({}).bot
    assert bot.enabled
    assert bot.poll_timeout == timedelta(seconds=50)
    assert bot.received.render({}) == "PDF erhalten, wird hochgeladen …"
    assert bot.help.render({}).startswith("Schick mir eine PDF")
    assert "\n/check – " in bot.help.render({})
    assert bot.check_started.render({}) == "Suche nach neuen Dateien …"
    assert bot.check_nothing_new.render({}) == "Keine neuen Dateien."
    for key in BOT_TEXTS:
        assert bot.text(key).where == f"bot.{key}"


def test_bot_note_defaults() -> None:
    bot = parse_config({}).bot
    assert bot.ask_for_note
    assert (bot.note_reminder_after, bot.note_timeout) == (timedelta(hours=6), timedelta(hours=12))
    values = {"file_name": "Plan", "pages": 3, "remaining": "6 Stunden", "count": 2}
    assert bot.note_question.render(values) == (
        "Neue Datei: Plan (3 Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe "
        "auf „Ohne Notiz“."
    )
    assert bot.no_note_button.render(values) == "Ohne Notiz"
    assert bot.no_note_toast.render(values) == "Wird ohne Notiz gesendet."
    assert bot.note_reminder.render(values) == (
        "Noch keine Antwort – ohne Notiz wird die Datei in 6 Stunden gesendet."
    )
    assert bot.note_too_late.render(values) == "Diese Datei wurde schon gesendet."
    assert bot.check_asked.render(values).startswith("2 neue Dateien gefunden.")


def test_bot_note_values() -> None:
    bot = parse_config(
        {
            "bot": {
                "ask_for_note": False,
                "note_reminder_after": "30m",
                "note_timeout": "1h",
                "note_reminder": "",
                "note_question": "{{ file_name }}: {{ pages }}",
            }
        }
    ).bot
    assert not bot.ask_for_note
    assert (bot.note_reminder_after, bot.note_timeout) == (
        timedelta(minutes=30),
        timedelta(hours=1),
    )
    assert bot.note_reminder.render({}) == ""
    assert bot.note_question.render({"file_name": "a", "pages": 1}) == "a: 1"


def test_bot_values() -> None:
    bot = parse_config(
        {"bot": {"enabled": False, "poll_timeout": "2m", "help": "", "too_large": "{{ date }}"}}
    ).bot
    assert not bot.enabled
    assert bot.poll_timeout == timedelta(minutes=2)
    assert bot.help.render({}) == ""
    assert bot.too_large.source == "{{ date }}"


@pytest.mark.parametrize(
    ("bot", "match"),
    [
        ({"enabled": "yes"}, r"bot\.enabled: must be true or false"),
        ({"poll_timeout": "0s"}, r"bot\.poll_timeout: must be between 1s and 5m, got 0s"),
        ({"poll_timeout": "6m"}, r"bot\.poll_timeout: must be between 1s and 5m"),
        ({"poll_timeout": 50}, r"bot\.poll_timeout: must be a duration"),
        ({"help": "{{ note }}"}, r"bot\.help: unknown template variable\(s\) note"),
        ({"already_sent": "{% if %}"}, r"bot\.already_sent: template syntax error"),
        ({"received": "x" * 5000}, r"bot\.received: the text is 5000 characters long"),
        ({"check_nothing_new": "{{ step }}"}, r"bot\.check_nothing_new: unknown template variable"),
        ({"check_nothing_new": "{% if %}"}, r"bot\.check_nothing_new: template syntax error"),
        ({"check_started": "{{ count }}"}, r"bot\.check_started: unknown template variable"),
        ({"check_started": "{% if %}"}, r"bot\.check_started: template syntax error"),
        ({"hello": "x"}, r"bot: unknown key\(s\) bot\.hello"),
        ({"ask_for_note": 1}, r"bot\.ask_for_note: must be true or false"),
        ({"note_reminder_after": "0s"}, r"bot\.note_reminder_after: must be more than 0"),
        (
            {"note_timeout": "6h"},
            r"bot\.note_timeout: must be longer than bot\.note_reminder_after",
        ),
        (
            {"note_reminder_after": "2h", "note_timeout": "1h"},
            r"bot\.note_timeout: must be longer than bot\.note_reminder_after \(2h\), got 1h",
        ),
        ({"note_timeout": "soon"}, r"bot\.note_timeout: must be a duration"),
        (
            {"note_question": "{{ note }}"},
            r"bot\.note_question: unknown template variable\(s\) note",
        ),
        ({"note_question": "{{ remaining }}"}, r"bot\.note_question: unknown template variable"),
        ({"note_question": "{% if %}"}, r"bot\.note_question: template syntax error"),
        ({"note_question": ""}, r"bot\.note_question: must not be empty"),
        ({"note_question": "x" * 1100}, r"bot\.note_question: the text is 1100 characters long"),
        ({"note_reminder": "{{ count }}"}, r"bot\.note_reminder: unknown template variable"),
        ({"note_reminder": "{{ remaining"}, r"bot\.note_reminder: template syntax error"),
        ({"no_note_button": ""}, r"bot\.no_note_button: must not be empty"),
        ({"no_note_button": "{{ file_name }}"}, r"bot\.no_note_button: unknown template variable"),
        ({"no_note_toast": "x" * 201}, r"bot\.no_note_toast: the text is 201 characters long"),
        ({"note_too_late": "{{ pages }}"}, r"bot\.note_too_late: unknown template variable"),
        ({"check_asked": "{{ remaining }}"}, r"bot\.check_asked: unknown template variable"),
    ],
)
def test_bot_errors(bot: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        parse_config({"bot": bot})


def test_bot_version() -> None:
    bot = parse_config({}).bot
    assert bot.version.render({"version": "1.4.0"}) == "kita-service 1.4.0"
    assert bot.help.render({}).endswith("\n\n/version – zeigt die laufende Version.")
    custom = parse_config({"bot": {"version": "Version {{ version }} am {{ date }}"}}).bot
    assert custom.version.render({"version": "0.0.0+gabc", "date": "14.12.2026"}) == (
        "Version 0.0.0+gabc am 14.12.2026"
    )
    assert parse_config({"bot": {"version": ""}}).bot.version.render({}) == ""


@pytest.mark.parametrize(
    ("table", "where"),
    [
        ({"message": {"template": "KW {{ version }}"}}, "message.template"),
        ({"stamp": {"text": "{{ version }}"}}, "stamp.text"),
        ({"errors": {"template": "{{ version }}"}}, "errors.template"),
        ({"notices": {"nothing_new": "{{ version }}"}}, "notices.nothing_new"),
        ({"notices": {"pdf_too_large": "{{ version }}"}}, "notices.pdf_too_large"),
        ({"ingest": {"name": "{{ version }}.pdf"}}, "ingest.name"),
        ({"bot": {"help": "{{ version }}"}}, "bot.help"),
        ({"bot": {"check_asked": "{{ version }}"}}, "bot.check_asked"),
        ({"bot": {"note_question": "{{ version }}"}}, "bot.note_question"),
    ],
)
def test_version_only_in_bot_version(table: dict, where: str) -> None:
    """The version stays out of every other text, above all the forwarded post."""
    with pytest.raises(ConfigError, match=rf"{where}: unknown template variable\(s\) version"):
        parse_config(table)
