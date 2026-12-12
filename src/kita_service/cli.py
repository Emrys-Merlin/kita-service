"""The `kita-service` command: `once` (dry run for now) and `check-config`."""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import kita_service
from kita_service.clock import Clock, SystemClock
from kita_service.config import (
    Config,
    ConfigError,
    config_path,
    load_config,
    log_level,
    rclone_location,
    work_dir,
)
from kita_service.render import PageRenderer, PdftoppmRenderer, RenderError, clear_pages
from kita_service.source import (
    RcloneSource,
    RemoteFile,
    Source,
    SourceError,
    SourceMissing,
    local_name,
    remote_root,
    select_candidates,
    sha256_file,
)

DEFAULT_OUT = "out"


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    renderer: PageRenderer | None = None,
    source: Source | None = None,
    clock: Clock | None = None,
) -> int:
    """Entry point; returns the exit code.

    Defaults: `sys.argv`, the process env, `pdftoppm`, rclone (from the env) and the system clock.
    Exit codes: 0 ok, 1 runtime failure, 2 config or usage error.
    """
    environ = os.environ if environ is None else environ
    clock = clock or SystemClock()
    args = _parser().parse_args(argv)
    try:
        _setup_logging(environ)
        path = config_path(environ)
        match args.command:
            case "once":
                config = load_config(path)
                return _once(args, config, environ, renderer or PdftoppmRenderer(), source, clock)
            case "check-config":
                config = load_config(path)
                return _check_config(path, config, environ, clock)
    except ConfigError as e:
        print(f"kita-service: configuration error: {e}", file=sys.stderr)
        return 2
    except (RenderError, SourceError, SourceMissing, OSError) as e:
        print(f"kita-service: {e}", file=sys.stderr)
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kita-service",
        description="Weekly group post helper: turns the new PDFs in a pCloud folder into "
        "Telegram posts (page images and the PDF), ready to forward by hand.",
        epilog="Configured by env vars: KITA_CONFIG, KITA_LOG_LEVEL, KITA_RCLONE_REMOTE, "
        "KITA_RCLONE_PATH, KITA_WORK_DIR.",
    )
    parser.add_argument("--version", action="version", version=kita_service.__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    once = sub.add_parser("once", help="run one cycle (dry run only so far)")
    once.add_argument("--dry-run", action="store_true", help="send and record nothing")
    once.add_argument(
        "--pdf", type=Path, help="local PDF to render instead of fetching from the remote"
    )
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


def _once(
    args: argparse.Namespace,
    config: Config,
    environ: Mapping[str, str],
    renderer: PageRenderer,
    source: Source | None,
    clock: Clock,
) -> int:
    if not args.dry_run:
        print("kita-service: sending is not implemented yet; use --dry-run", file=sys.stderr)
        return 2
    out: Path = args.out
    if args.pdf is not None:
        pdf: Path = args.pdf
        if not pdf.is_file():
            print(f"kita-service: PDF not found: {pdf}", file=sys.stderr)
            return 2
        _render(pdf, out, config, renderer)
        return 0
    if source is None:
        location = rclone_location(environ)
        source = RcloneSource(location.remote, location.path)
    candidates = select_candidates(
        source.list(), clock.now(), config.source.pattern, config.source.max_age_days
    )
    print(f"Dry run: {len(candidates)} file(s) on the remote")
    work = work_dir(environ)
    used: set[str] = set()
    for remote_file in candidates:
        local = source.copy(remote_file, work)
        print(f"Fetched {_describe(remote_file, config)}")
        print(f"  sha256 {sha256_file(local)}")
        _render(local, out / _unique(Path(local_name(remote_file)).stem, used), config, renderer)
    return 0


def _render(pdf: Path, out: Path, config: Config, renderer: PageRenderer) -> None:
    out.mkdir(parents=True, exist_ok=True)
    clear_pages(out)
    pages = renderer.render(pdf, out, config.render.dpi, config.render.jpeg_quality)
    print(f"Dry run: {len(pages)} page(s) from {pdf} written to {out}/")
    for page in pages:
        print(f"  {page}")


def _describe(remote_file: RemoteFile, config: Config) -> str:
    modified = remote_file.mod_time.astimezone(config.timezone).strftime("%Y-%m-%d %H:%M %Z")
    return f"{remote_file.path} ({remote_file.size} bytes, modified {modified})"


def _unique(name: str, used: set[str]) -> str:
    """`name`, or `name-2`, `name-3`, … if an earlier file of this run already took it."""
    candidate, n = name, 1
    while candidate.casefold() in used:
        n += 1
        candidate = f"{name}-{n}"
    used.add(candidate.casefold())
    return candidate


def _check_config(path: Path, config: Config, environ: Mapping[str, str], clock: Clock) -> int:
    print(f"Config file: {path}")
    print(f"Timezone: {config.timezone.key}")
    print(f"Render: {config.render.dpi} dpi, JPEG quality {config.render.jpeg_quality}")
    print(f"Source: {_source_line(config, environ, clock)}")
    print(f"Log level: {log_level(environ)}")
    print(f"Config OK: {path}")
    return 0


def _source_line(config: Config, environ: Mapping[str, str], clock: Clock) -> str:
    """The selection in words, resolved for now; rclone is not called."""
    try:
        location = rclone_location(environ)
        where = remote_root(location.remote, location.path)
    except ConfigError:
        where = "(KITA_RCLONE_REMOTE not set)"
    line = f"files matching {config.source.pattern!r} in {where}"
    days = config.source.max_age_days
    if not days:
        return f"{line}, any age"
    since = (clock.now() - timedelta(days=days)).astimezone(config.timezone)
    return f"{line}, modified since {since:%Y-%m-%d %H:%M %Z} ({days} day(s))"
