from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kita_service.config import (
    Config,
    ConfigError,
    RcloneLocation,
    RenderConfig,
    SourceConfig,
    TelegramConfig,
    TelegramSettings,
    config_path,
    load_config,
    log_level,
    parse_config,
    rclone_location,
    telegram_settings,
    work_dir,
)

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


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ({"send_pdf": "no"}, "telegram.send_pdf: must be true or false"),
        ({"send_pdf": 0}, "telegram.send_pdf: must be true or false"),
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
