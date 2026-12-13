"""The `kita-service` command: `once` and `check-config`."""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
    telegram_settings,
    work_dir,
)
from kita_service.message import MESSAGE_FILE, render_message
from kita_service.post import PostError, Step, check_post, describe_plan, plan_post, send_post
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
from kita_service.stamp import Pages, StampError, color_hex, stamp_pages
from kita_service.telegram import BotApiClient, TelegramClient, TelegramError
from kita_service.templates import (
    EXAMPLE_FILE_NAME,
    EXAMPLE_NOTE,
    EXAMPLE_PAGE,
    EXAMPLE_PAGES,
    TemplateRenderError,
    example_values,
    template_values,
)

DEFAULT_OUT = "out"
PAGES_DIR = "pages"
PLAN_FILE = "plan.txt"


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    renderer: PageRenderer | None = None,
    source: Source | None = None,
    clock: Clock | None = None,
    telegram: TelegramClient | None = None,
) -> int:
    """Entry point; returns the exit code.

    Defaults: `sys.argv`, the process env, `pdftoppm`, rclone (from the env), the system clock
    and the Bot API (token from the env).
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
                renderer = renderer or PdftoppmRenderer()
                return _once(args, config, environ, renderer, source, clock, telegram)
            case "check-config":
                config = load_config(path)
                return _check_config(path, config, environ, clock)
    except ConfigError as e:
        print(f"kita-service: configuration error: {e}", file=sys.stderr)
        return 2
    except (
        RenderError,
        SourceError,
        SourceMissing,
        TemplateRenderError,
        StampError,
        PostError,
        TelegramError,
        OSError,
    ) as e:
        print(f"kita-service: {e}", file=sys.stderr)
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kita-service",
        description="Weekly group post helper: turns the new PDFs in a pCloud folder into "
        "Telegram posts (page images and the PDF), ready to forward by hand.",
        epilog="Configured by env vars: KITA_CONFIG, KITA_LOG_LEVEL, KITA_RCLONE_REMOTE, "
        "KITA_RCLONE_PATH, KITA_WORK_DIR, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.",
    )
    parser.add_argument("--version", action="version", version=kita_service.__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    once = sub.add_parser("once", help="run one cycle: fetch, render and send")
    once.add_argument("--dry-run", action="store_true", help="send and record nothing")
    once.add_argument(
        "--pdf", type=Path, help="local PDF to render instead of fetching from the remote"
    )
    once.add_argument(
        "--out",
        type=Path,
        help="output folder (default: out with --dry-run, else KITA_WORK_DIR/pages)",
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


@dataclass(frozen=True)
class _Post:
    """One rendered PDF and the messages it becomes."""

    pdf: Path
    out: Path
    steps: list[Step]


def _once(
    args: argparse.Namespace,
    config: Config,
    environ: Mapping[str, str],
    renderer: PageRenderer,
    source: Source | None,
    clock: Clock,
    telegram: TelegramClient | None,
) -> int:
    dry_run: bool = args.dry_run
    # Fail on missing Telegram settings before fetching or rendering anything.
    settings = None if dry_run else telegram_settings(environ)
    out: Path = args.out or (Path(DEFAULT_OUT) if dry_run else work_dir(environ) / PAGES_DIR)
    prefix = "Dry run: " if dry_run else ""
    posts: list[_Post] = []
    if args.pdf is not None:
        pdf: Path = args.pdf
        if not pdf.is_file():
            print(f"kita-service: PDF not found: {pdf}", file=sys.stderr)
            return 2
        posts.append(_prepare(pdf, out, config, renderer, clock, prefix))
    else:
        if source is None:
            location = rclone_location(environ)
            source = RcloneSource(location.remote, location.path)
        candidates = select_candidates(
            source.list(), clock.now(), config.source.pattern, config.source.max_age_days
        )
        print(f"{prefix}{len(candidates)} file(s) on the remote")
        work = work_dir(environ)
        used: set[str] = set()
        for remote_file in candidates:
            local = source.copy(remote_file, work)
            print(f"Fetched {_describe(remote_file, config)}")
            print(f"  sha256 {sha256_file(local)}")
            folder = out / _unique(Path(local_name(remote_file)).stem, used)
            posts.append(_prepare(local, folder, config, renderer, clock, prefix))
    if dry_run:
        for post in posts:
            _write_plan(post)
        return 0
    assert settings is not None
    # Check every post before sending any, so a too-large page sends nothing at all.
    for post in posts:
        check_post(post.steps)
    client = telegram or BotApiClient(settings.token)
    try:
        for post in posts:
            ids = send_post(client, settings.chat_id, post.steps)
            print(f"Sent {post.pdf.name}: {len(ids)} message(s)")
    finally:
        if isinstance(client, BotApiClient):
            client.close()
    return 0


def _prepare(
    pdf: Path, out: Path, config: Config, renderer: PageRenderer, clock: Clock, prefix: str
) -> _Post:
    """Render `pdf` into `out`, render its message and plan its post."""
    out.mkdir(parents=True, exist_ok=True)
    clear_pages(out)
    (out / MESSAGE_FILE).unlink(missing_ok=True)
    (out / PLAN_FILE).unlink(missing_ok=True)
    pages = renderer.render(pdf, out, config.render.dpi, config.render.jpeg_quality)
    print(f"{prefix}{len(pages)} page(s) from {pdf} written to {out}/")
    for page in pages:
        print(f"  {page}")
    now = clock.now()
    message = render_message(config, now, file_name=pdf.stem, pages=len(pages))
    (out / MESSAGE_FILE).write_text(message + "\n", encoding="utf-8")
    _print_text(f"Message ({out / MESSAGE_FILE})", message)
    if config.stamp.enabled:
        values = template_values(now, config.timezone, file_name=pdf.stem, pages=len(pages))
        stamped = stamp_pages(
            pages,
            lambda page: config.stamp.text.render(values | {"page": page, "caption": message}),
            config.stamp.pages,
            config.stamp.style,
            config.render.jpeg_quality,
        )
        print(f"{prefix}stamped {len(stamped)} page(s)")
    steps = plan_post(pages, pdf, message, config.telegram.send_pdf)
    return _Post(pdf, out, steps)


def _write_plan(post: _Post) -> None:
    plan = describe_plan(post.steps)
    path = post.out / PLAN_FILE
    path.write_text(plan, encoding="utf-8")
    _print_text(f"Dry run: plan ({path})", plan)


def _print_text(label: str, text: str) -> None:
    """`label:` and then `text` indented by two spaces, line by line."""
    print(f"{label}:")
    for line in text.splitlines() or ["(empty)"]:
        print(f"  {line}" if line else "")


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
    message = _message_preview(config, clock)
    _print_text("Message (example values)", message)
    print(f"Stamp: {_stamp_line(config)}")
    if config.stamp.enabled:
        _print_text("Stamp text (example values, page 1)", _stamp_preview(config, clock, message))
    print(f"Telegram: {_telegram_line(config, environ)}")
    print(f"Log level: {log_level(environ)}")
    print(f"Config OK: {path}")
    return 0


def _message_preview(config: Config, clock: Clock) -> str:
    """The message for now, with example values for the file name, page count and note."""
    try:
        return render_message(
            config, clock.now(), file_name=EXAMPLE_FILE_NAME, pages=EXAMPLE_PAGES, note=EXAMPLE_NOTE
        )
    except TemplateRenderError as e:
        raise ConfigError(str(e)) from e


def _stamp_line(config: Config) -> str:
    stamp = config.stamp
    if not stamp.enabled:
        return "off"
    style = stamp.style
    pages = "first page" if stamp.pages is Pages.FIRST else "all pages"
    font = str(style.font) if style.font else "bundled font"
    return (
        f"on, {pages}, {style.position.value}, font size {style.font_size:g} and margin "
        f"{style.margin:g} of the page height, {font}, colour {color_hex(style.color)} on "
        f"{color_hex(style.background)}"
    )


def _stamp_preview(config: Config, clock: Clock, caption: str) -> str:
    """The stamp text for page 1 now, with the example values and the previewed message."""
    values = example_values(config.timezone, clock.now())
    try:
        return config.stamp.text.render(values | {"page": EXAMPLE_PAGE, "caption": caption})
    except TemplateRenderError as e:
        raise ConfigError(str(e)) from e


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


def _telegram_line(config: Config, environ: Mapping[str, str]) -> str:
    """What a post contains and whether the bot settings are complete; never the token."""
    contents = "page images, then the PDF" if config.telegram.send_pdf else "page images only"
    try:
        telegram_settings(environ)
        state = "bot and chat set"
    except ConfigError as e:
        state = str(e)
    return f"{contents}; {state}"
