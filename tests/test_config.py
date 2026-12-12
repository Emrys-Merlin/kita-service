from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kita_service.config import (
    Config,
    ConfigError,
    RenderConfig,
    config_path,
    load_config,
    log_level,
    parse_config,
)

ROOT = Path(__file__).parent.parent


def test_defaults() -> None:
    config = parse_config({})
    assert config == Config(timezone=ZoneInfo("Europe/Berlin"), render=RenderConfig(150, 90))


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
