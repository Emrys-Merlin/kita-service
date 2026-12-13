"""Exceptions shared by several modules (kept here so they import nothing)."""


class ConfigError(ValueError):
    """The config file or the environment is invalid."""


__all__ = ["ConfigError"]
