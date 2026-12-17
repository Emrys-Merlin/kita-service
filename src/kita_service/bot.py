"""The Telegram bot: reads the operator's chat while `kita-service run` runs and acts on commands.

`Bot.run` is a task next to the reconcile loop (`Service.run`). It long-polls `getUpdates`
(`[bot] poll_timeout`), handles each update once and records it in the state database, then
acknowledges it with the next request's `offset`. A failed poll is logged and retried with a
growing pause (`BACKOFF_MIN` … `BACKOFF_MAX`); the bot never stops the service. The poll times go
to the health state, so a poller that cannot reach Telegram (a broken token) makes the service
down.

Rules (`CLAUDE.md`): only updates from `TELEGRAM_CHAT_ID` are handled; any other chat is ignored
without an answer and logged with its chat id only. Anything the bot does not understand gets no
answer either.

**Dispatch.** An update goes through three tables, each open for more entries:

- `Bot.update_handlers`: update kind → handler: `message`, and `callback_query` (a tap on a
  button) while questions for a note are on. The kinds in it are the `allowed_updates` of
  `getUpdates`. A new kind is a new entry here, plus its chat in `Update.chat_id` for the chat
  check.
- `Bot.commands`: command name → `BotCommand` (handler and menu description), for a message that
  starts with a command (`/ingest`, `/ingest@botname`, as a `bot_command` entity at offset 0).
  The commands with a description form the chat's command menu (`setMyCommands`, set at the
  start), in the order of the table.
- `Bot.message_handlers`: tried in order for a message that is no known command (a text reply to
  one of the bot's messages, for example); the first that returns True has handled it.

`/ingest` downloads the PDF to `KITA_WORK_DIR` and runs `kita_service.ingest.run_ingest` under
the service's pipeline lock, so an ingest and the weekly check never run at the same time. As a
reply to one of the bot's own messages about a file (a question for a note, its reminder, a
message of a post) it posts that file again from the folder instead (`kita_service.resend`):
nothing is downloaded or uploaded.
`/check` answers `check_started` at once, then runs the folder check now (`Service.check_now`),
under the same lock; it is not the week's scheduled check. What it answers after the check is
decided by `check_answer`.
`/version` answers `bot.version` with `kita_service.__version__`, at once and without the lock.

**Questions for a note.** With `[bot] ask_for_note` on, the bot turns them on in the service
(`Service.ask_for_notes`): the folder check then asks about each new file (`kita_service.notes`).
A text reply to a question is the note (a message handler); a tap on its button is "no note"
(the `callback_query` handler). Either is recorded, then the file is posted under the lock. A
second answer gets `[bot] note_too_late` once the file is posted; while its post is not out (it
failed), it gets `[bot] note_retry` and the post is tried again at once (`Notes.retry`).

**Threads.** The bot calls Telegram through its own client (the CLI gives it a `BotApiClient` of
its own), one request at a time, each in a daemon thread: a long poll in flight never delays the
shutdown. The pipeline's client and the state database are used only under the pipeline lock
(`Service.locked`).
"""

import asyncio
import contextlib
import logging
import shutil
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

import kita_service
from kita_service.config import BOT_TEXTS, format_duration
from kita_service.errors import FailedStep, StepFailed
from kita_service.ingest import run_ingest
from kita_service.notes import Notes, parse_callback_data
from kita_service.notify import report_failure
from kita_service.pipeline import CheckResult
from kita_service.resend import resend
from kita_service.service import Service
from kita_service.store import NoteOutcome
from kita_service.telegram import Document, Message, TelegramClient, TelegramError, Update
from kita_service.templates import TemplateRenderError, time_values

logger = logging.getLogger(__name__)

MAX_DOWNLOAD = 20 * 1024 * 1024
"""The Bot API's download limit: 20 MB."""
BACKOFF_MIN = timedelta(seconds=5)
BACKOFF_MAX = timedelta(minutes=5)
DOWNLOADS = "telegram"
"""The folder under `KITA_WORK_DIR` the PDFs are downloaded to (one subfolder per update)."""
INGEST_OUT = "ingest"
"""The folder under the pages folder an ingested PDF's pages are rendered to."""
DEFAULT_FILE_NAME = "document.pdf"
MAX_NAME = 200
PDF_MIME = "application/pdf"

CommandHandler = Callable[["Command"], Awaitable[None]]
"""Handles one command from the operator."""
MessageHandler = Callable[[Message, Update], Awaitable[bool]]
"""Looks at a message that is no known command; True if it handled it."""
UpdateHandler = Callable[[Update], Awaitable[None]]
"""Handles one update of a kind (from the operator's chat)."""


@dataclass(frozen=True)
class Command:
    """A command in a message: `/ingest@botname force Sommerfest` → name `ingest`, args
    `force Sommerfest`."""

    name: str
    """Lower case, without the `/` and the `@botname`."""
    args: str
    """The rest of the text, stripped."""
    message: Message
    update_id: int


@dataclass(frozen=True)
class BotCommand:
    """A command the bot knows: its handler and its description in the command menu (None:
    not in the menu)."""

    handler: CommandHandler
    description: str | None = None


def parse_command(message: Message) -> tuple[str, str] | None:
    """(name, args) of the command `message` starts with, or None.

    A command is a `bot_command` entity at offset 0 (Telegram marks them in texts and captions).
    """
    entity = next((e for e in message.entities if e.type == "bot_command" and e.offset == 0), None)
    if entity is None:
        return None
    # Entity offsets and lengths count UTF-16 code units.
    encoded = message.text.encode("utf-16-le")
    word = encoded[: entity.length * 2].decode("utf-16-le", errors="ignore")
    rest = encoded[entity.length * 2 :].decode("utf-16-le", errors="ignore")
    name = word.removeprefix("/").split("@", 1)[0].lower()
    return (name, rest.strip()) if name else None


def ingest_args(args: str) -> tuple[bool, str]:
    """(force, note) of `/ingest`'s arguments: a first word `force` (any case) sets force, the
    rest is the note."""
    parts = args.split(maxsplit=1)
    if parts and parts[0].lower() == "force":
        return True, parts[1].strip() if len(parts) > 1 else ""
    return False, args.strip()


def check_answer(result: CheckResult) -> str | None:
    """The answer (a key of `[bot]`) to a `/check` that completed with `result`; None if the posts
    themselves are the answer. A check that asked about files says so (`check_asked`, with
    `count`)."""
    if result.asked:
        return "check_asked"
    if result.posted:
        return None
    return "check_nothing_new"


def is_pdf(document: Document) -> bool:
    """A PDF by its MIME type or its name."""
    name = (document.file_name or "").lower()
    return document.mime_type == PDF_MIME or name.endswith(".pdf")


def safe_file_name(name: str | None) -> str:
    """`name` as a plain file name to save a download under: no folders, no control characters,
    no leading dots, at most `MAX_NAME` characters (keeping the extension)."""
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip().lstrip(".").strip()
    if not name:
        return DEFAULT_FILE_NAME
    if len(name) > MAX_NAME:
        suffix = PurePosixPath(name).suffix
        suffix = suffix if len(suffix) <= 10 else ""
        name = name[: MAX_NAME - len(suffix)].rstrip() + suffix
    return name


class Bot:
    """The poller and the commands. `client` is the bot's own Telegram client."""

    def __init__(self, service: Service, client: TelegramClient, chat_id: str) -> None:
        self.service = service
        self.client = client
        self.chat_id = chat_id
        self.config = service.config.bot
        self.offset: int | None = None
        """The next update id to ask for; every one before it is handled."""
        self.update_handlers: dict[str, UpdateHandler] = {"message": self.handle_message}
        self.commands: dict[str, BotCommand] = {
            "ingest": BotCommand(self.ingest, "PDF hochladen und als Beitrag zurückschicken"),
            "check": BotCommand(self.check, "Ordner jetzt nach neuen PDFs durchsuchen"),
            "help": BotCommand(self.help, "Kurze Anleitung"),
            "version": BotCommand(self.version, "Laufende Version anzeigen"),
            "start": BotCommand(self.help),
        }
        self.message_handlers: list[MessageHandler] = []
        self.notes: Notes | None = None
        if self.config.ask_for_note:
            self.notes = service.ask_for_notes()
            self.update_handlers["callback_query"] = self.handle_callback_query
            self.message_handlers.append(self.note_reply)
        service.health.poll_timeout = self.config.poll_timeout

    @property
    def allowed_updates(self) -> list[str]:
        return list(self.update_handlers)

    @property
    def menu(self) -> list[tuple[str, str]]:
        """The command menu: (name, description) of every command that has a description."""
        return [(name, c.description) for name, c in self.commands.items() if c.description]

    # --- the poll loop ------------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> None:
        """Poll and handle updates until `stop` is set. A `Service` task."""
        await self.start()
        backoff = BACKOFF_MIN
        while not stop.is_set():
            try:
                updates = await self.poll(stop)
            except Exception as e:  # noqa: BLE001 - every failure is logged and retried
                if stop.is_set():
                    return
                delay = _delay(backoff, e)
                self.service.health.record_poll(self.service.clock.now(), ok=False)
                logger.warning(
                    "polling Telegram failed: %s; trying again in %s", e, format_duration(delay)
                )
                if await _sleep_or_stop(self.service, stop, delay):
                    return
                backoff = min(backoff * 2, BACKOFF_MAX)
                continue
            if updates is None:  # stopped
                return
            backoff = BACKOFF_MIN
            self.service.health.record_poll(self.service.clock.now(), ok=True)
            for update in updates:
                if stop.is_set():
                    return
                await self.handle(update)

    async def start(self) -> None:
        """Before the first poll: set the command menu (a failure is only logged) and continue
        after the last update handled before."""
        if not self.chat_id.lstrip("-").isdigit():
            logger.warning(
                "TELEGRAM_CHAT_ID is not a numeric chat id: the bot cannot match messages to it "
                "and ignores every message"
            )
        try:
            await off_loop(self.client.set_my_commands, self.menu)
        except Exception as e:  # noqa: BLE001 - the menu is a convenience
            logger.warning("could not set the bot's command menu: %s", e)
        last = await self.service.locked(self.service.store.last_update_id)
        self.offset = None if last is None else last + 1
        logger.info(
            "bot polling Telegram (timeout %s), answering chat %s only",
            format_duration(self.config.poll_timeout),
            self.chat_id,
        )

    async def poll(self, stop: asyncio.Event) -> list[Update] | None:
        """One `getUpdates` request from `offset` on; None if `stop` was set first."""
        timeout = int(self.config.poll_timeout.total_seconds())
        request = asyncio.ensure_future(
            off_loop(self.client.get_updates, self.offset, timeout, self.allowed_updates)
        )
        stopped = asyncio.ensure_future(stop.wait())
        try:
            done, _ = await asyncio.wait({request, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
        if request not in done:
            # The request's thread ends on its own; nobody waits for it.
            request.cancel()
            return None
        return request.result()

    async def handle(self, update: Update) -> None:
        """Handle `update` once: dispatch it, then record it and move the offset past it.

        An update from another chat is only logged (with its chat id) and skipped: nothing is
        answered or recorded. A failure while handling is logged; the update still counts as
        handled, so one bad update cannot block the ones after it.
        """
        if self.offset is not None and update.update_id < self.offset:
            logger.debug("update %d was handled before", update.update_id)
            return
        if update.chat_id != self.chat_id:
            logger.info(
                "ignoring update %d from chat %s: not TELEGRAM_CHAT_ID",
                update.update_id,
                update.chat_id or "unknown",
            )
            self.offset = update.update_id + 1
            return
        health = self.service.health
        health.start_handling(self.service.clock.now())
        try:
            await self.dispatch(update)
        except Exception:
            logger.exception("handling update %d failed", update.update_id)
        finally:
            health.end_handling()
        try:
            await self.service.locked(
                self.service.store.record_update,
                update.update_id,
                update.kind,
                self.service.clock.now(),
            )
        except Exception:
            logger.exception("could not record update %d as handled", update.update_id)
        self.offset = update.update_id + 1

    async def dispatch(self, update: Update) -> None:
        """An update from the operator's chat: the handler of its kind, if any."""
        handler = self.update_handlers.get(update.kind)
        if handler is None:
            logger.debug("update %d: kind %s not handled", update.update_id, update.kind)
            return
        await handler(update)

    async def handle_message(self, update: Update) -> None:
        """A command → its handler; anything else → the message handlers; else no answer."""
        message = update.message
        if message is None:
            return
        parsed = parse_command(message)
        if parsed is not None and parsed[0] in self.commands:
            name, args = parsed
            logger.info("update %d: /%s", update.update_id, name)
            await self.commands[name].handler(Command(name, args, message, update.update_id))
            return
        for handler in self.message_handlers:
            if await handler(message, update):
                return
        logger.debug("update %d: nothing to do", update.update_id)

    # --- answers ------------------------------------------------------------------------------

    async def answer(
        self,
        key: str,
        reply_to: int | None,
        at: datetime | None = None,
        extra: Mapping[str, object] | None = None,
    ) -> int | None:
        """Send the answer `key` (`[bot] <key>`, with the time variables of `at`, default now,
        and `extra`) as a reply to `reply_to`. An empty text sends nothing. Never raises: a
        failure is logged.
        """
        assert key in BOT_TEXTS, key
        service = self.service
        try:
            values = time_values(at or service.clock.now(), service.config.timezone)
            text = self.config.text(key).render(values | dict(extra or {}))
        except TemplateRenderError:
            logger.exception("bot.%s failed; no answer sent", key)
            return None
        if not text:
            return None
        try:
            return await off_loop(self.client.send_message, self.chat_id, text, reply_to)
        except Exception as e:  # noqa: BLE001 - logged; the operator sees no answer
            logger.error("could not send the answer bot.%s: %s", key, e)  # noqa: TRY400
            return None

    # --- commands -----------------------------------------------------------------------------

    async def help(self, command: Command) -> None:
        """`/start`, `/help`: the usage text."""
        await self.answer("help", command.message.message_id)

    async def version(self, command: Command) -> None:
        """`/version`: the running version (`bot.version`). No arguments; any text after the
        command is ignored. It takes no lock, so it answers at once, also while a job runs."""
        await self.answer(
            "version", command.message.message_id, extra={"version": kita_service.__version__}
        )

    async def ingest(self, command: Command) -> None:
        """`/ingest [force] [note]` with a PDF, or as a reply to one: upload it and post it. As a
        reply to the bot's own message about a file: post that file again from the folder."""
        message = command.message
        reply_to = message.message_id
        document = message.document
        if document is None and message.reply_to is not None:
            replied = message.reply_to.message_id
            store = self.service.store
            sha256 = await self.service.locked(store.file_of_message, replied)
            if sha256 is not None:
                await self.resend(command, sha256)
                return
            document = message.reply_to.document
        if document is None or not is_pdf(document):
            await self.answer("not_a_pdf", reply_to)
            return
        if document.file_size is not None and document.file_size > MAX_DOWNLOAD:
            await self.answer("too_large", reply_to)
            return
        force, note = ingest_args(command.args)
        await self.answer("received", reply_to)
        service = self.service
        folder = service.work / DOWNLOADS / str(command.update_id)
        try:
            pdf = await self._download(document, folder, reply_to)
            if pdf is None:
                return
            try:
                result = await service.locked(
                    run_ingest,
                    service.pipeline,
                    service.notifier,
                    service.source,
                    pdf,
                    service.out / INGEST_OUT,
                    note=note,
                    force=force,
                    reply_to=reply_to,
                )
            except StepFailed as failure:
                # Reported to the chat by run_ingest, as an answer to the command.
                logger.info("/ingest in update %d failed: %s", command.update_id, failure.step)
                return
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        if result.already_sent:
            post = result.post.post
            at = post.completed_at if post is not None else None
            await self.answer("already_sent", reply_to, at)

    async def resend(self, command: Command, sha256: str) -> None:
        """`/ingest [force] [note]` as a reply to the bot's message about the file `sha256`: post
        it again from the folder (`kita_service.resend`). An open question for it is closed with
        this note; `force` is needed only for a file that was posted."""
        reply_to = command.message.message_id
        force, note = ingest_args(command.args)
        logger.info("update %d: posting %s again from the folder", command.update_id, sha256)
        await self.answer("resend_received", reply_to)
        service = self.service
        notes = self.notes or Notes(service.pipeline, service.notifier, service.work, service.out)
        try:
            result = await service.locked(
                resend, notes, service.source, sha256, note=note, force=force, reply_to=reply_to
            )
        except StepFailed as failure:
            # Reported to the chat by resend, as an answer to the command.
            logger.info("/ingest in update %d failed: %s", command.update_id, failure.step)
            return
        if result.gone:
            await self.answer("file_gone", reply_to)
        elif result.post is not None and result.already_sent:
            post = result.post.post
            at = post.completed_at if post is not None else None
            await self.answer("already_sent", reply_to, at)

    async def check(self, command: Command) -> None:
        """`/check`: run the folder check now and post every new file. No arguments; any text
        after the command is ignored.

        It answers `check_started` at once, before waiting for the lock, so the operator sees the
        command arrived also while another job runs; a failure to send it does not stop the check.
        """
        reply_to = command.message.message_id
        await self.answer("check_started", reply_to)
        service = self.service
        try:
            result = await service.locked(service.check_now, reply_to=reply_to)
        except StepFailed as failure:
            # Reported to the chat by check_now, as an answer to the command.
            logger.info("/check in update %d failed: %s", command.update_id, failure.step)
            return
        key = check_answer(result)
        if key is not None:
            await self.answer(key, reply_to, extra={"count": len(result.asked)})

    # --- answers to a question for a note -----------------------------------------------------

    async def note_reply(self, message: Message, update: Update) -> bool:
        """A text reply to a question for a note: the note. Not a reply to an open question (or
        no text) → not handled."""
        notes = self.notes
        question = message.reply_to
        note = message.text.strip()
        if notes is None or question is None or not note:
            return False
        store = self.service.store
        pending = await self.service.locked(store.pending_note_by_question, question.message_id)
        if pending is None:
            return False
        logger.info("update %d: a note for pending note %d", update.update_id, pending.id)
        await self._answered(notes, pending.id, NoteOutcome.NOTE, note, message.message_id)
        return True

    async def handle_callback_query(self, update: Update) -> None:
        """A tap on a button: "no note" for the question it is on. Every tap is answered
        (`answerCallbackQuery`), so the phone stops waiting."""
        query = update.callback_query
        notes = self.notes
        if query is None or notes is None:
            return
        note_id = parse_callback_data(query.data)
        if note_id is None:
            logger.debug("update %d: unknown button %r", update.update_id, query.data)
            await self._answer_query(query.id)
            return
        logger.info("update %d: no note for pending note %d", update.update_id, note_id)
        reply_to = query.message.message_id if query.message is not None else None
        await self._answered(notes, note_id, NoteOutcome.NO_NOTE, "", reply_to, query.id)

    async def _answered(
        self,
        notes: Notes,
        note_id: int,
        outcome: NoteOutcome,
        note: str,
        reply_to: int | None,
        query_id: str | None = None,
    ) -> None:
        """Record the answer and post the file. A second answer gets `bot.note_too_late` if the
        file is posted; if its post is not out yet, the post is tried again now (`Notes.retry`),
        with the first answer's note."""
        service = self.service
        result = await service.locked(notes.answer, note_id, outcome, note)
        if result.note is None:
            if query_id is not None:
                await self._answer_query(query_id)
            return
        if not result.accepted:
            if query_id is not None:
                await self._answer_query(query_id)
            if result.note.done:
                await self.answer("note_too_late", reply_to)
            else:
                await service.locked(notes.retry, note_id, reply_to)
            return
        if query_id is not None:
            await self._answer_query(query_id, "no_note_toast")
        await service.locked(notes.finish, note_id)

    async def _answer_query(self, query_id: str, key: str | None = None) -> None:
        """Answer a button tap, with the notice `[bot] <key>` if given. Never raises."""
        text = None
        try:
            if key is not None:
                values = time_values(self.service.clock.now(), self.service.config.timezone)
                text = self.config.text(key).render(values) or None
            await off_loop(self.client.answer_callback_query, query_id, text)
        except Exception as e:  # noqa: BLE001 - logged; the phone stops waiting on its own
            logger.warning("could not answer the button tap: %s", e)

    async def _download(self, document: Document, folder: Path, reply_to: int) -> Path | None:
        """Download `document` into `folder` under its own (safe) name; a failure is reported
        to the chat (step `upload`) and gives None."""
        pdf = folder / safe_file_name(document.file_name)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            return await off_loop(self.client.download_file, document.file_id, pdf)
        except Exception as e:  # noqa: BLE001 - reported to the chat
            failure = StepFailed(FailedStep.UPLOAD, e)
            service = self.service
            await service.locked(report_failure, service.notifier, failure, reply_to=reply_to)
            return None


async def off_loop[T](fn: Callable[..., T], *args: object) -> T:
    """`fn(*args)` in a new daemon thread. Unlike `asyncio.to_thread`, a call still running when
    the event loop ends (a long poll at shutdown) delays neither the loop's end nor the exit."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def set_result(result: T) -> None:
        if not future.done():
            future.set_result(result)

    def set_exception(error: BaseException) -> None:
        if not future.done():
            future.set_exception(error)

    def work() -> None:
        # A closed loop (RuntimeError) means nobody waits for the result any more.
        try:
            result = fn(*args)
        except BaseException as e:  # noqa: BLE001 - handed to the waiting coroutine
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(set_exception, e)
        else:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(set_result, result)

    threading.Thread(target=work, name="telegram", daemon=True).start()
    return await future


def _delay(backoff: timedelta, error: Exception) -> timedelta:
    """The pause after a failed poll: `backoff`, or longer if Telegram asks for it (429)."""
    retry_after = error.retry_after if isinstance(error, TelegramError) else None
    if retry_after is not None:
        return max(backoff, timedelta(seconds=retry_after))
    return backoff


async def _sleep_or_stop(service: Service, stop: asyncio.Event, delay: timedelta) -> bool:
    """Wait `delay` on the service's clock; True if `stop` was set first."""
    sleep = asyncio.ensure_future(service.clock.sleep(delay))
    stopped = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({sleep, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        sleep.cancel()
        stopped.cancel()
    return stop.is_set()


__all__ = [
    "BACKOFF_MAX",
    "BACKOFF_MIN",
    "MAX_DOWNLOAD",
    "Bot",
    "BotCommand",
    "Command",
    "CommandHandler",
    "MessageHandler",
    "UpdateHandler",
    "check_answer",
    "ingest_args",
    "is_pdf",
    "off_loop",
    "parse_command",
    "safe_file_name",
]
