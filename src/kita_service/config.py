"""Settings: a TOML config file (behaviour) plus env vars (deployment values).

Everything is validated at load time, so a bad config fails on startup instead of on Monday at
18:00. All settings objects are frozen.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(ValueError):
    """The config file or the environment is invalid."""


DEFAULT_CONFIG_PATH = "config.toml"
DEFAULT_TIMEZONE = "Europe/Berlin"
DEFAULT_LOG_LEVEL = "INFO"
DPI_RANGE = (72, 300)
JPEG_QUALITY_RANGE = (1, 100)


@dataclass(frozen=True)
class RenderConfig:
    """How PDF pages become images."""

    dpi: int = 150
    jpeg_quality: int = 90


@dataclass(frozen=True)
class Config:
    """The whole config file."""

    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(DEFAULT_TIMEZONE))
    render: RenderConfig = field(default_factory=RenderConfig)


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
    _reject_unknown(data, {"timezone", "render"}, "config")
    return Config(
        timezone=_timezone(data.get("timezone", DEFAULT_TIMEZONE)),
        render=_render(_table(data.get("render"), "render")),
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


__all__ = [
    "Config",
    "ConfigError",
    "RenderConfig",
    "config_path",
    "load_config",
    "log_level",
    "parse_config",
]
