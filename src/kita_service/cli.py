"""The `kita-service` command: `run`, `once`, `ingest`, `health`, `check-config` and `backup`."""

import argparse
import asyncio
import logging
import os
import signal
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import httpx

import kita_service
from kita_service.backup import DEFAULT_KEEP, BackupError, backup
from kita_service.bot import Bot
from kita_service.clock import Clock, SystemClock
from kita_service.config import (
    BOT_TEXTS,
    Config,
    ConfigError,
    PdfTooLarge,
    config_path,
    db_path,
    format_duration,
    health_port,
    load_config,
    log_level,
    rclone_location,
    telegram_settings,
    work_dir,
)
from kita_service.errors import StepFailed
from kita_service.health import PATH as HEALTH_PATH
from kita_service.ingest import run_ingest, target_name
from kita_service.message import render_message
from kita_service.notify import Notifier, report_failure, run_succeeded
from kita_service.pipeline import FoundFile, Pipeline, check, echo_text, post_file
from kita_service.post import DOCUMENT_MAX_BYTES, PostError, format_size
from kita_service.redaction import install_log_redaction, redact
from kita_service.render import PageRenderer, PdftoppmRenderer, RenderError
from kita_service.schedule import next_slot
from kita_service.service import Service, Task
from kita_service.source import (
    RcloneSource,
    Source,
    SourceError,
    SourceMissing,
    matches_pattern,
    remote_root,
    sha256_file,
)
from kita_service.stamp import Pages, StampError, color_hex
from kita_service.store import Store, StoreError
from kita_service.telegram import BotApiClient, TelegramClient, TelegramError
from kita_service.templates import (
    EXAMPLE_EXT,
    EXAMPLE_FILE_NAME,
    EXAMPLE_NOTE,
    EXAMPLE_ORIGINAL_NAME,
    EXAMPLE_PAGE,
    EXAMPLE_PAGES,
    Template,
    TemplateRenderError,
    example_values,
)

DEFAULT_OUT = "out"
PAGES_DIR = "pages"
HEALTH_TIMEOUT = 5.0
# Shorter than one week plus the catch-up window, a file can age out between two checks.
WEEK_DAYS = 7

logger = logging.getLogger(__name__)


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
            case "health":
                return _health(environ)
            case "backup":
                return _backup(args, environ, clock)
            case "run":
                config = load_config(path)
                renderer = renderer or PdftoppmRenderer()
                return _run(config, environ, renderer, source, clock, telegram)
            case "once":
                config = load_config(path)
                renderer = renderer or PdftoppmRenderer()
                return _once(args, config, environ, renderer, source, clock, telegram)
            case "ingest":
                config = load_config(path)
                renderer = renderer or PdftoppmRenderer()
                return _ingest(args, config, environ, renderer, source, clock, telegram)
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
        StoreError,
        sqlite3.Error,
        PostError,
        TelegramError,
        OSError,
        BackupError,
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
        "KITA_RCLONE_PATH, KITA_WORK_DIR, KITA_DB, KITA_HEALTH_PORT, TELEGRAM_BOT_TOKEN, "
        "TELEGRAM_CHAT_ID.",
    )
    parser.add_argument("--version", action="version", version=kita_service.__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    sub.add_parser(
        "run",
        help="run the service until SIGTERM or SIGINT: the weekly check on its schedule, "
        "the bot's commands (/ingest, /check), the health endpoint",
    )
    once = sub.add_parser("once", help="run the folder check once: post every new file (or --pdf)")
    once.add_argument("--dry-run", action="store_true", help="send and record nothing")
    once.add_argument(
        "--force",
        action="store_true",
        help="post again: every current candidate (or --pdf), even if seen or already sent",
    )
    once.add_argument(
        "--pdf", type=Path, help="local PDF to render instead of fetching from the remote"
    )
    once.add_argument(
        "--out",
        type=Path,
        help="output folder (default: out with --dry-run, else KITA_WORK_DIR/pages)",
    )
    ingest = sub.add_parser(
        "ingest",
        help="upload a local PDF to the base folder on the remote and post it right away",
    )
    ingest.add_argument("--pdf", type=Path, required=True, help="the PDF to upload and post")
    ingest.add_argument(
        "--note", default="", help="short text for the message (the template variable note)"
    )
    ingest.add_argument(
        "--force",
        action="store_true",
        help="upload and post again, even if this PDF was already sent",
    )
    ingest.add_argument(
        "--dry-run",
        action="store_true",
        help="show the target name and write the post to --out; upload, send and record nothing",
    )
    ingest.add_argument(
        "--out",
        type=Path,
        help="output folder (default: out with --dry-run, else KITA_WORK_DIR/pages)",
    )
    sub.add_parser(
        "health",
        help="ask the running service whether it is healthy (GET /health on KITA_HEALTH_PORT); "
        "exit code 0 when it is up, 1 when it is down or does not answer",
    )
    sub.add_parser("check-config", help="validate the config file and print the settings")
    backup_cmd = sub.add_parser(
        "backup",
        help="back up the state database (a consistent snapshot, also while the service runs), "
        "rclone.conf and the files of open questions into a new dated folder in DEST, and keep "
        "only the newest backups",
    )
    backup_cmd.add_argument("dest", type=Path, metavar="DEST", help="the backup folder")
    backup_cmd.add_argument(
        "--keep",
        type=_positive_int,
        default=DEFAULT_KEEP,
        metavar="N",
        help=f"how many backups to keep in DEST, the new one included (default {DEFAULT_KEEP})",
    )
    return parser


def _positive_int(raw: str) -> int:
    if not raw.isdigit() or int(raw) < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of at least 1, got {raw!r}")
    return int(raw)


def _setup_logging(environ: Mapping[str, str]) -> None:
    """Log to stdout, with every record redacted like the error messages: the bot token (read
    here, before the settings are validated) by value, anything credential-like by pattern."""
    logging.basicConfig(
        stream=sys.stdout,
        level=log_level(environ),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    install_log_redaction((environ.get("TELEGRAM_BOT_TOKEN", "").strip(),))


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
    force: bool = args.force
    # Fail on missing Telegram settings before fetching or rendering anything.
    settings = None if dry_run else telegram_settings(environ)
    out: Path = args.out or (Path(DEFAULT_OUT) if dry_run else work_dir(environ) / PAGES_DIR)
    pdf: Path | None = args.pdf
    if pdf is not None and not pdf.is_file():
        print(f"kita-service: PDF not found: {pdf}", file=sys.stderr)
        return 2
    if pdf is None and source is None:
        location = rclone_location(environ)
        source = RcloneSource(location.remote, location.path)
    db = db_path(environ)
    # The dry run reads the state from an in-memory copy, so the file stays as it is.
    store = Store.snapshot(db) if dry_run else Store(db)
    client: TelegramClient | None = None
    if settings is not None:
        client = telegram or BotApiClient(settings.token)
    try:
        chat_id = settings.chat_id if settings else ""
        pipeline = Pipeline(config, store, renderer, clock, client, chat_id)
        secrets = (settings.token,) if settings else ()
        notifier = Notifier(config, store, clock, client, chat_id, secrets)
        try:
            if pdf is not None:
                post_file(pipeline, FoundFile(pdf, sha256_file(pdf)), out, force=force)
            else:
                assert source is not None
                result = check(pipeline, source, work_dir(environ), out, force=force)
                if not result.posted:
                    # Not an error, and no notice either: only the weekly check sends one.
                    print(f"{pipeline.prefix}nothing new")
                elif dry_run and not force and _asks_for_note(config):
                    # `once` never asks; say what the service's folder check would do instead.
                    for posted in result.posted:
                        print(
                            f"Dry run: {posted.file.name}: would ask for a note first "
                            "(in run's folder check; once posts without asking)"
                        )
        except StepFailed as failure:
            report_failure(notifier, failure)
            reason = redact(str(failure), secrets)
            print(f"kita-service: {failure.step} failed: {reason}", file=sys.stderr)
            return 1
        run_succeeded(notifier)
    finally:
        store.close()
        if isinstance(client, BotApiClient):
            client.close()
    return 0


def _ingest(
    args: argparse.Namespace,
    config: Config,
    environ: Mapping[str, str],
    renderer: PageRenderer,
    source: Source | None,
    clock: Clock,
    telegram: TelegramClient | None,
) -> int:
    dry_run: bool = args.dry_run
    # Fail on missing settings before uploading or rendering anything.
    settings = None if dry_run else telegram_settings(environ)
    if source is None:
        location = rclone_location(environ)
        source = RcloneSource(location.remote, location.path)
    out: Path = args.out or (Path(DEFAULT_OUT) if dry_run else work_dir(environ) / PAGES_DIR)
    pdf: Path = args.pdf
    if not pdf.is_file():
        print(f"kita-service: PDF not found: {pdf}", file=sys.stderr)
        return 2
    db = db_path(environ)
    store = Store.snapshot(db) if dry_run else Store(db)
    client: TelegramClient | None = None
    if settings is not None:
        client = telegram or BotApiClient(settings.token)
    try:
        chat_id = settings.chat_id if settings else ""
        pipeline = Pipeline(config, store, renderer, clock, client, chat_id)
        secrets = (settings.token,) if settings else ()
        notifier = Notifier(config, store, clock, client, chat_id, secrets)
        try:
            run_ingest(pipeline, notifier, source, pdf, out, note=args.note, force=args.force)
        except StepFailed as failure:
            reason = redact(str(failure), secrets)
            print(f"kita-service: {failure.step} failed: {reason}", file=sys.stderr)
            return 1
    finally:
        store.close()
        if isinstance(client, BotApiClient):
            client.close()
    return 0


def _run(
    config: Config,
    environ: Mapping[str, str],
    renderer: PageRenderer,
    source: Source | None,
    clock: Clock,
    telegram: TelegramClient | None,
) -> int:
    """The long-running service, until SIGTERM or SIGINT (exit code 0)."""
    settings = telegram_settings(environ)
    port = health_port(environ)
    if source is None:
        location = rclone_location(environ)
        source = RcloneSource(location.remote, location.path)
    work = work_dir(environ)
    store = Store(db_path(environ))
    client = telegram or BotApiClient(settings.token)
    # The bot polls through a client of its own: the pipeline's is used from its worker thread.
    bot_client: TelegramClient | None = None
    if config.bot.enabled:
        bot_client = telegram or BotApiClient(settings.token)
    try:
        echo = logger.info
        pipeline = Pipeline(config, store, renderer, clock, client, settings.chat_id, echo)
        notifier = Notifier(config, store, clock, client, settings.chat_id, (settings.token,), echo)
        service = Service(config, store, pipeline, notifier, source, work, work / PAGES_DIR, clock)
        schedule = config.schedule
        logger.info(
            "kita-service %s starting: weekly check on %s at %s (%s), catch-up %s",
            kita_service.__version__,
            schedule.weekday_name,
            f"{schedule.at:%H:%M}",
            config.timezone.key,
            format_duration(schedule.catch_up),
        )
        tasks: list[Task] = []
        if bot_client is not None:
            tasks.append(Bot(service, bot_client, settings.chat_id).run)
        else:
            logger.info("bot off (bot.enabled = false): no commands are read")
        asyncio.run(_serve(service, port, tasks))
    finally:
        store.close()
        for each in (client, bot_client):
            if isinstance(each, BotApiClient):
                each.close()
    return 0


async def _serve(service: Service, port: int, tasks: Sequence[Task] = ()) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await service.run(stop, tasks, health_port=port)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)


def _health(environ: Mapping[str, str]) -> int:
    """Print the service's health; 0 when it is up."""
    port = health_port(environ)
    if port == 0:
        print("kita-service: the health endpoint is off (KITA_HEALTH_PORT=0)", file=sys.stderr)
        return 1
    url = f"http://localhost:{port}{HEALTH_PATH}"
    try:
        # No proxy from the environment: the service is on this host.
        response = httpx.get(url, timeout=HEALTH_TIMEOUT, trust_env=False)
        body = response.json()
    except (httpx.HTTPError, ValueError) as e:
        print(f"kita-service: no answer from {url}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if not isinstance(body, dict):
        print(f"kita-service: unexpected answer from {url}: {response.text[:200]}", file=sys.stderr)
        return 1
    status = body.get("status", "unknown")
    print(f"{status} (HTTP {response.status_code}, version {body.get('version', '?')})")
    for reason in body.get("reasons", []):
        print(f"  down: {reason}")
    for warning in body.get("warnings", []):
        print(f"  warning: {warning}")
    return 0 if response.status_code == 200 and status == "up" else 1


def _backup(args: argparse.Namespace, environ: Mapping[str, str], clock: Clock) -> int:
    rclone = environ.get("RCLONE_CONFIG", "").strip()
    result = backup(
        args.dest,
        db_path(environ),
        Path(rclone) if rclone else None,
        work_dir(environ),
        clock.now(),
        args.keep,
    )
    for warning in result.warnings:
        print(f"kita-service: warning: {warning}", file=sys.stderr)
    print(f"Backed up to {result.folder}: {', '.join(result.files)}")
    for folder in result.removed:
        print(f"Removed old backup {folder.name}")
    return 0


def _check_config(path: Path, config: Config, environ: Mapping[str, str], clock: Clock) -> int:
    print(f"Config file: {path}")
    print(f"Timezone: {config.timezone.key}")
    print(f"Render: {config.render.dpi} dpi, JPEG quality {config.render.jpeg_quality}")
    print(f"Source: {_source_line(config, environ, clock)}")
    message = _message_preview(config, clock)
    echo_text(print, "Message (example values)", message)
    print(f"Stamp: {_stamp_line(config)}")
    if config.stamp.enabled:
        echo_text(
            print, "Stamp text (example values, page 1)", _stamp_preview(config, clock, message)
        )
    print(f"Telegram: {_telegram_line(config, environ)}")
    _text_previews(config, clock)
    ingest_name = _ingest_preview(config, clock)
    print(
        f"Ingest: {EXAMPLE_ORIGINAL_NAME}{EXAMPLE_EXT} is stored as {ingest_name!r} "
        f"in the base folder (a counter is added on a name clash)"
    )
    print(f"Schedule: {_schedule_line(config)}")
    print(f"Bot: {_bot_line(config)}")
    if config.bot.enabled:
        for key in BOT_TEXTS:
            _echo_preview(f"bot.{key}", config.bot.text(key), config, clock)
    nxt = next_slot(config.schedule, config.timezone, clock.now())
    print(f"Next scheduled check: {nxt:%Y-%m-%d %H:%M %Z}")
    for warning in (_max_age_warning(config), _ingest_pattern_warning(config, ingest_name)):
        if warning is not None:
            print(f"Warning: {warning}")
    port = health_port(environ)
    print(f"Health endpoint: {f'port {port}, path {HEALTH_PATH}' if port else 'off'}")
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


def _text_previews(config: Config, clock: Clock) -> None:
    """The error message and the notices, rendered now with the example values."""
    _echo_preview("errors.template", config.errors.template, config, clock)
    _echo_preview("notices.nothing_new", config.notices.nothing_new, config, clock)
    _echo_preview("notices.pdf_too_large", config.notices.pdf_too_large, config, clock)


def _echo_preview(key: str, template: Template, config: Config, clock: Clock) -> None:
    """`key (example values):` and the template rendered now; `(empty)` if it renders empty."""
    try:
        text = template.render(example_values(config.timezone, clock.now()))
    except TemplateRenderError as e:
        raise ConfigError(str(e)) from e
    echo_text(print, f"{key} (example values)", text)


def _ingest_preview(config: Config, clock: Clock) -> str:
    """The name an example PDF would be uploaded under now, without a counter."""
    try:
        return target_name(
            config.ingest.name,
            f"{EXAMPLE_ORIGINAL_NAME}{EXAMPLE_EXT}",
            clock.now(),
            config.timezone,
            lambda _: False,
        )
    except TemplateRenderError as e:
        raise ConfigError(str(e)) from e


def _ingest_pattern_warning(config: Config, name: str) -> str | None:
    """A warning if an ingested file would not be a candidate of the folder check."""
    if matches_pattern(name, config.source.pattern):
        return None
    return (
        f"the example ingest.name {name!r} does not match source.pattern "
        f"{config.source.pattern!r}: the folder check does not see ingested files"
    )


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


def _schedule_line(config: Config) -> str:
    schedule = config.schedule
    return (
        f"weekly check on {schedule.weekday_name} at {schedule.at:%H:%M} "
        f"({config.timezone.key}), catch-up {format_duration(schedule.catch_up)}, "
        f"retry every {format_duration(schedule.retry_interval)}, "
        f"tick {format_duration(schedule.tick)}"
    )


def _asks_for_note(config: Config) -> bool:
    """Whether `run`'s folder check asks for a note before it posts a new file."""
    return config.bot.enabled and config.bot.ask_for_note


def _bot_line(config: Config) -> str:
    bot = config.bot
    if not bot.enabled:
        return "off (run reads no commands)"
    timeout = format_duration(bot.poll_timeout)
    line = f"on in run: /ingest, /check, /help, /version; long polling with timeout {timeout}"
    if not bot.ask_for_note:
        return f"{line}; the folder check posts without asking for a note"
    return (
        f"{line}; the folder check asks for a note first, reminds after "
        f"{format_duration(bot.note_reminder_after)}, posts without one after "
        f"{format_duration(bot.note_timeout)}"
    )


def _max_age_warning(config: Config) -> str | None:
    """A warning if a file can age out of `source.max_age_days` between two weekly checks."""
    days = config.source.max_age_days
    gap = timedelta(days=WEEK_DAYS) + config.schedule.catch_up
    if not days or timedelta(days=days) >= gap:
        return None
    return (
        f"source.max_age_days ({days}) is shorter than one week plus schedule.catch_up "
        f"({gap / timedelta(days=1):g} days): a file can age out between two weekly checks"
    )


def _telegram_line(config: Config, environ: Mapping[str, str]) -> str:
    """What a post contains and whether the bot settings are complete; never the token."""
    contents = "page images only"
    if config.telegram.send_pdf:
        limit = format_size(DOCUMENT_MAX_BYTES)
        over = (
            "left out if over"
            if config.telegram.pdf_too_large is PdfTooLarge.SKIP
            else "nothing sent if it is over"
        )
        contents = f"page images, then the PDF ({over} {limit})"
    try:
        telegram_settings(environ)
        state = "bot and chat set"
    except ConfigError as e:
        state = str(e)
    return f"{contents}; {state}"
