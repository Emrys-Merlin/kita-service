"""The `kita-service` command: `once` (dry run for now) and `check-config`."""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import kita_service
from kita_service.config import Config, ConfigError, config_path, load_config, log_level
from kita_service.render import PageRenderer, PdftoppmRenderer, RenderError, clear_pages

DEFAULT_OUT = "out"


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    renderer: PageRenderer | None = None,
) -> int:
    """Entry point; returns the exit code. Defaults: `sys.argv`, the process env, `pdftoppm`.

    Exit codes: 0 ok, 1 runtime failure, 2 config or usage error.
    """
    environ = os.environ if environ is None else environ
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "once" and args.dry_run and args.pdf is None:
        parser.error("once --dry-run needs --pdf PATH")
    try:
        _setup_logging(environ)
        path = config_path(environ)
        match args.command:
            case "once":
                return _once(args, load_config(path), renderer or PdftoppmRenderer())
            case "check-config":
                return _check_config(path, load_config(path), log_level(environ))
    except ConfigError as e:
        print(f"kita-service: configuration error: {e}", file=sys.stderr)
        return 2
    except (RenderError, OSError) as e:
        print(f"kita-service: {e}", file=sys.stderr)
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kita-service",
        description="Weekly group post helper: turns this week's PDF from pCloud into one "
        "Telegram post (page images and the PDF), ready to forward by hand.",
        epilog="Configured by env vars: KITA_CONFIG, KITA_LOG_LEVEL.",
    )
    parser.add_argument("--version", action="version", version=kita_service.__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    once = sub.add_parser("once", help="run one weekly cycle (dry run only so far)")
    once.add_argument("--dry-run", action="store_true", help="send and record nothing")
    once.add_argument("--pdf", type=Path, help="local PDF to render (required with --dry-run)")
    once.add_argument(
        "--out", type=Path, default=Path(DEFAULT_OUT), help="output folder (default: out)"
    )
    sub.add_parser("check-config", help="validate the config file and print the settings")
    return parser


def _setup_logging(environ: Mapping[str, str]) -> None:
    logging.basicConfig(
        stream=sys.stdout,
        level=log_level(environ),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )


def _once(args: argparse.Namespace, config: Config, renderer: PageRenderer) -> int:
    if not args.dry_run:
        print("kita-service: sending is not implemented yet; use --dry-run", file=sys.stderr)
        return 2
    pdf: Path = args.pdf
    if not pdf.is_file():
        print(f"kita-service: PDF not found: {pdf}", file=sys.stderr)
        return 2
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    clear_pages(out)
    pages = renderer.render(pdf, out, config.render.dpi, config.render.jpeg_quality)
    print(f"Dry run: {len(pages)} page(s) from {pdf} written to {out}/")
    for page in pages:
        print(f"  {page}")
    return 0


def _check_config(path: Path, config: Config, level: str) -> int:
    print(f"Config file: {path}")
    print(f"Timezone: {config.timezone.key}")
    print(f"Render: {config.render.dpi} dpi, JPEG quality {config.render.jpeg_quality}")
    print(f"Log level: {level}")
    print(f"Config OK: {path}")
    return 0
