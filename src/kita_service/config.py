"""Settings: a TOML config file (behaviour) plus env vars (deployment values).

Everything is validated at load time, so a bad config fails on startup instead of on Monday at
18:00. All settings objects are frozen.
"""

import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kita_service.errors import ConfigError
from kita_service.templates import (
    MESSAGE_VARIABLES,
    Template,
    TemplateRenderError,
    check_caption,
    compile_template,
    example_values,
)

DEFAULT_CONFIG_PATH = "config.toml"
DEFAULT_TIMEZONE = "Europe/Berlin"
DEFAULT_LOG_LEVEL = "INFO"
DPI_RANGE = (72, 300)
JPEG_QUALITY_RANGE = (1, 100)
MAX_AGE_DAYS_RANGE = (0, 3650)
DEFAULT_MESSAGE_TEMPLATE = "KW {{ iso_week }}/{{ iso_year }}{% if note %} {{ note }}{% endif %}"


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


@dataclass(frozen=True)
class Config:
    """The whole config file."""

    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo(DEFAULT_TIMEZONE))
    render: RenderConfig = field(default_factory=RenderConfig)
    source: SourceConfig = field(default_factory=SourceConfig)
    message: MessageConfig = field(default_factory=MessageConfig)


@dataclass(frozen=True)
class RcloneLocation:
    """Where the PDFs live: an rclone remote and a base folder on it (env vars)."""

    remote: str
    path: str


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
    _reject_unknown(data, {"timezone", "render", "source", "message"}, "config")
    timezone = _timezone(data.get("timezone", DEFAULT_TIMEZONE))
    return Config(
        timezone=timezone,
        render=_render(_table(data.get("render"), "render")),
        source=_source(_table(data.get("source"), "source")),
        message=_message(_table(data.get("message"), "message"), timezone),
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


def work_dir(environ: Mapping[str, str]) -> Path:
    """Where fetched files go: `KITA_WORK_DIR`, else `kita-service/work` in the temp dir."""
    raw = environ.get("KITA_WORK_DIR", "").strip()
    return Path(raw) if raw else Path(tempfile.gettempdir()) / "kita-service" / "work"


__all__ = [
    "Config",
    "ConfigError",
    "MessageConfig",
    "RcloneLocation",
    "RenderConfig",
    "SourceConfig",
    "config_path",
    "load_config",
    "log_level",
    "parse_config",
    "rclone_location",
    "work_dir",
]
