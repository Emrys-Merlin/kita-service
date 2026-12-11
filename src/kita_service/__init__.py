"""kita-service — weekly group post helper: a PDF from pCloud becomes one Telegram post."""

import sys
from importlib.metadata import PackageNotFoundError, version

try:
    # Set at build time from the git tag (hatch-vcs), see pyproject.toml.
    __version__ = version("kita-service")
except PackageNotFoundError:  # pragma: no cover - only when running from an uninstalled tree
    __version__ = "0.0.0+unknown"


def main() -> None:
    """Console script entry point: `kita-service <command>`."""
    from kita_service.cli import main as cli_main

    sys.exit(cli_main())
