"""The `kita-service` command.

Bootstrap: only `--version` and `--help`. The subcommands (`once`, `run`, `check-config`,
`health`) arrive with the MVP issues; see docs/explanation/build-brief.md.
"""

import argparse
from collections.abc import Sequence

import kita_service


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the exit code. Default: `sys.argv`."""
    parser = _parser()
    parser.parse_args(argv)
    # No subcommands yet: without arguments, show what the command can do.
    parser.print_help()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kita-service",
        description="Weekly group post helper: turns this week's PDF from pCloud into one "
        "Telegram post (page images and the PDF), ready to forward by hand.",
    )
    parser.add_argument("--version", action="version", version=kita_service.__version__)
    return parser
