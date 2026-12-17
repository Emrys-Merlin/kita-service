"""The bot: commands, the chat check, exactly-once handling, the poll loop (fakes, fixed clock)."""

import asyncio
import hashlib
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fakes import FakeRenderer, FakeSource

import kita_service
from kita_service.bot import (
    BACKOFF_MAX,
    MAX_DOWNLOAD,
    Bot,
    BotCommand,
    Command,
    check_answer,
    ingest_args,
    is_pdf,
    parse_command,
    safe_file_name,
)
from kita_service.clock import FixedClock, IsoWeek
from kita_service.config import Config, parse_config
from kita_service.health import check
from kita_service.notify import Notifier
from kita_service.pipeline import CheckResult, FoundFile, Pipeline, PostResult
from kita_service.render import RenderError
from kita_service.schedule import Action
from kita_service.service import Service
from kita_service.source import SourceError
from kita_service.store import PostSource, SeenOutcome, Store
from kita_service.telegram import (
    BotApiClient,
    Document,
    Entity,
    FakeTelegramClient,
    Message,
    SentCall,
    TelegramError,
    Update,
    parse_update,
)

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 18, 0, tzinfo=BERLIN)  # Monday, ISO week 51
CHAT = "42"
STRANGER = "666"
PDF = b"%PDF-1.4 Wochenplan"
RECEIVED = "PDF erhalten, wird hochgeladen …"
NOTHING_NEW = "Keine neuen Dateien."
STARTED = "Suche nach neuen Dateien …"


# --- building updates ----------------------------------------------------------------------------


def command_entities(text: str) -> list[dict[str, Any]]:
    if not text.startswith("/"):
        return []
    word = text.split(maxsplit=1)[0]
    return [{"type": "bot_command", "offset": 0, "length": len(word.encode("utf-16-le")) // 2}]


def document(
    file_id: str = "file-1",
    name: str | None = "Wochenplan.pdf",
    mime: str | None = "application/pdf",
    size: int | None = len(PDF),
) -> dict[str, Any]:
    doc: dict[str, Any] = {"file_id": file_id, "file_unique_id": "u" + file_id}
    for key, value in (("file_name", name), ("mime_type", mime), ("file_size", size)):
        if value is not None:
            doc[key] = value
    return doc


def message(
    message_id: int = 100,
    *,
    chat: str = CHAT,
    text: str | None = None,
    caption: str | None = None,
    doc: dict[str, Any] | None = None,
    reply: dict[str, Any] | None = None,
    from_bot: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "message_id": message_id,
        "date": 1765731600,
        "chat": {"id": int(chat), "type": "private"},
        "from": {"id": int(chat), "is_bot": from_bot, "first_name": "Op"},
    }
    if text is not None:
        data["text"] = text
        if entities := command_entities(text):
            data["entities"] = entities
    if caption is not None:
        data["caption"] = caption
        if entities := command_entities(caption):
            data["caption_entities"] = entities
    if doc is not None:
        data["document"] = doc
    if reply is not None:
        data["reply_to_message"] = reply
    return data


def update(update_id: int, msg: dict[str, Any]) -> Update:
    parsed = parse_update({"update_id": update_id, "message": msg})
    assert parsed is not None
    return parsed


def ingest_update(update_id: int = 1, caption: str = "/ingest", **kw: Any) -> Update:
    return update(update_id, message(100 + update_id, caption=caption, doc=document(), **kw))


# --- the service and the bot ---------------------------------------------------------------------


class Setup:
    """A service with fakes and a bot on the same fake Telegram client."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        store: Store,
        clock: FixedClock | None = None,
        config: Config | None = None,
        source: FakeSource | None = None,
        renderer: FakeRenderer | None = None,
    ) -> None:
        # The commands' tests post right away; the questions for a note are tested on their own.
        self.config = config or parse_config({"bot": {"ask_for_note": False}})
        self.clock = clock or FixedClock(NOW)
        self.store = store
        self.telegram = FakeTelegramClient()
        self.telegram.files["file-1"] = PDF
        self.source = source or FakeSource()
        self.renderer = renderer or FakeRenderer(2)
        pipeline = Pipeline(
            self.config, store, self.renderer, self.clock, self.telegram, CHAT, echo=_quiet
        )
        notifier = Notifier(self.config, store, self.clock, self.telegram, CHAT, echo=_quiet)
        self.work = tmp_path / "work"
        self.service = Service(
            self.config,
            store,
            pipeline,
            notifier,
            self.source,
            self.work,
            self.work / "pages",
            self.clock,
        )
        self.bot = Bot(self.service, self.telegram, CHAT)

    def handle(self, *updates: Update) -> None:
        async def go() -> None:
            for u in updates:
                await self.bot.handle(u)

        asyncio.run(go())

    @property
    def calls(self) -> list[SentCall]:
        return self.telegram.calls

    def methods(self) -> list[str]:
        return [call.method for call in self.calls]

    def texts(self) -> list[str]:
        return [call.text or "" for call in self.calls if call.method == "sendMessage"]


def _quiet(_: str) -> None:
    pass


@pytest.fixture
def store() -> Any:
    with Store(":memory:") as s:
        yield s


@pytest.fixture
def setup(tmp_path: Path, store: Store) -> Setup:
    return Setup(tmp_path, store=store)


# --- parsing -------------------------------------------------------------------------------------


def test_parse_update_and_message() -> None:
    reply = message(5, caption="Plan", doc=document("f9", size=123))
    u = update(7, message(8, caption="/ingest@kita_bot force", doc=None, reply=reply))
    assert u.update_id == 7
    assert u.kind == "message"
    assert u.chat_id == CHAT
    m = u.message
    assert m is not None
    assert (m.message_id, m.text, m.document) == (8, "/ingest@kita_bot force", None)
    assert m.reply_to is not None
    assert m.reply_to.document == Document("f9", "Wochenplan.pdf", "application/pdf", 123)
    assert m.reply_to.reply_to is None


def test_parse_update_tolerates_odd_input() -> None:
    assert parse_update({"message": {}}) is None
    assert parse_update({"update_id": True}) is None
    odd = parse_update({"update_id": 3, "edited_message": {"message_id": 1}})
    assert odd is not None
    assert (odd.kind, odd.message, odd.chat_id) == ("edited_message", None, None)
    bare = parse_update({"update_id": 4, "message": {"message_id": "x", "chat": {"id": 1}}})
    assert bare is not None
    assert bare.message is None
    m = parse_update(
        {
            "update_id": 5,
            "message": {
                "message_id": 1,
                "chat": {"id": -100},
                "text": 7,
                "entities": [{"type": "bot_command"}, "x"],
                "document": {"file_id": "f", "file_size": "big"},
            },
        }
    )
    assert m is not None
    assert m.message == Message(1, "-100", "", (), Document("f"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/ingest", ("ingest", "")),
        ("/ingest force Sommerfest", ("ingest", "force Sommerfest")),
        ("/INGEST@Kita_Bot  Sommerfest ", ("ingest", "Sommerfest")),
        ("/help", ("help", "")),
        ("/ingest 😀 Fest", ("ingest", "😀 Fest")),
        ("hallo /ingest", None),
        ("hallo", None),
    ],
)
def test_parse_command(text: str, expected: tuple[str, str] | None) -> None:
    m = update(1, message(text=text)).message
    assert m is not None
    assert parse_command(m) == expected


def test_parse_command_counts_utf16() -> None:
    # Entity lengths count UTF-16 code units; the emoji right after the command is two of them.
    m = Message(1, CHAT, "/ingest😀 Fest", (Entity("bot_command", 0, 7),))
    assert parse_command(m) == ("ingest", "😀 Fest")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("", (False, "")),
        ("Sommerfest", (False, "Sommerfest")),
        ("force", (True, "")),
        ("FORCE Sommerfest", (True, "Sommerfest")),
        ("force   Sommer fest ", (True, "Sommer fest")),
        ("forced", (False, "forced")),
        ("Sommerfest force", (False, "Sommerfest force")),
    ],
)
def test_ingest_args(args: str, expected: tuple[bool, str]) -> None:
    assert ingest_args(args) == expected


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        (Document("f", "plan.pdf", None), True),
        (Document("f", "PLAN.PDF", "application/octet-stream"), True),
        (Document("f", None, "application/pdf"), True),
        (Document("f", "plan.docx", "application/msword"), False),
        (Document("f"), False),
    ],
)
def test_is_pdf(doc: Document, expected: bool) -> None:
    assert is_pdf(doc) is expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Wochenplan.pdf", "Wochenplan.pdf"),
        (None, "document.pdf"),
        ("", "document.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a\\b\\c.pdf", "c.pdf"),
        ("..", "document.pdf"),
        (".hidden.pdf", "hidden.pdf"),
        ("bad\x00\nname.pdf", "badname.pdf"),
        ("x" * 300 + ".pdf", "x" * 196 + ".pdf"),
    ],
)
def test_safe_file_name(name: str | None, expected: str) -> None:
    assert safe_file_name(name) == expected


# --- /ingest -------------------------------------------------------------------------------------


def test_ingest_from_the_chat_posts_once_and_replies(setup: Setup, store: Store) -> None:
    u = ingest_update(1)
    setup.handle(u)
    assert setup.methods() == ["sendMessage", "sendMediaGroup", "sendDocument"]
    received = setup.calls[0]
    assert (received.chat_id, received.text, received.reply_to) == (CHAT, RECEIVED, 101)
    assert setup.calls[1].caption == "KW 51/2026"
    assert setup.calls[2].files[0].name == "Wochenplan.pdf"
    assert [f.path for f in setup.source.uploaded] == ["2026-KW51_Wochenplan.pdf"]
    assert setup.telegram.downloads == ["file-1"]
    (post,) = store.posts()
    assert (post.source, post.file_name, post.completed) == (
        PostSource.INGEST,
        "Wochenplan.pdf",
        True,
    )
    assert post.sha256 == hashlib.sha256(PDF).hexdigest()
    assert store.last_update_id() == 1
    assert setup.bot.offset == 2
    assert not (setup.work / "telegram" / "1").exists()  # the download is cleaned up

    # The same update delivered again: nothing at all.
    setup.handle(u)
    assert len(setup.calls) == 3
    assert setup.telegram.downloads == ["file-1"]


def test_same_update_after_a_restart_is_not_handled(
    tmp_path: Path, setup: Setup, store: Store
) -> None:
    setup.handle(ingest_update(5))
    # A new bot on the same database continues after the last handled update.
    restarted = Setup(tmp_path, store=store)
    restarted.telegram.updates = [ingest_update(5), ingest_update(6, caption="/help")]

    async def go() -> list[Update] | None:
        await restarted.bot.start()
        return await restarted.bot.poll(asyncio.Event())

    pending = asyncio.run(go())
    assert restarted.bot.offset == 6
    assert restarted.telegram.polls[0][0] == 6
    assert pending is not None
    assert [u.update_id for u in pending] == [6]


def test_handling_again_after_a_crash_does_not_post_twice(
    tmp_path: Path, setup: Setup, store: Store
) -> None:
    """Crashed after the post, before the update was recorded: handled again, nothing re-sent."""
    setup.handle(ingest_update(1))
    store._conn.execute("DELETE FROM telegram_updates")
    again = Setup(tmp_path, store=store)
    again.handle(ingest_update(1))
    assert again.methods() == ["sendMessage", "sendMessage"]
    assert again.texts() == [
        RECEIVED,
        "Diese PDF wurde schon am 14.12.2026 gesendet. Mit /ingest force schicke ich sie noch "
        "einmal.",
    ]
    assert again.calls[1].reply_to == 101
    assert len(store.posts()) == 1
    assert len(setup.source.uploaded) == 1


def test_force_and_note(setup: Setup, store: Store) -> None:
    setup.handle(ingest_update(1))
    setup.clock.set(NOW + timedelta(days=1))
    setup.handle(ingest_update(2, caption="/ingest@kita_bot force Sommerfest"))
    albums = [call for call in setup.calls if call.method == "sendMediaGroup"]
    assert [call.caption for call in albums] == ["KW 51/2026", "KW 51/2026 Sommerfest"]
    assert len(store.posts()) == 2
    assert store.posts()[1].forced
    assert [f.path for f in setup.source.uploaded] == [
        "2026-KW51_Wochenplan.pdf",
        "2026-KW51_Wochenplan_2.pdf",
    ]


def test_note_without_force(setup: Setup) -> None:
    setup.handle(ingest_update(1, caption="/ingest Sommerfest"))
    album = next(call for call in setup.calls if call.method == "sendMediaGroup")
    assert album.caption == "KW 51/2026 Sommerfest"


def test_ingest_as_a_reply_to_a_document(setup: Setup, store: Store) -> None:
    original = message(50, doc=document(), caption="Neuer Plan")
    setup.handle(update(3, message(51, text="/ingest", reply=original)))
    assert setup.methods() == ["sendMessage", "sendMediaGroup", "sendDocument"]
    assert setup.calls[0].reply_to == 51
    assert len(store.posts()) == 1


@pytest.mark.parametrize(
    "msg",
    [
        message(60, caption="/ingest", doc=document(name="plan.docx", mime="application/msword")),
        message(61, text="/ingest"),
        message(62, text="/ingest", reply=message(5, text="kein Dokument")),
    ],
)
def test_not_a_pdf_gets_the_hint(setup: Setup, store: Store, msg: dict[str, Any]) -> None:
    setup.handle(update(1, msg))
    assert setup.texts() == [
        "Bitte schick eine PDF als Datei mit der Bildunterschrift /ingest, oder antworte mit "
        "/ingest auf eine PDF im Chat."
    ]
    assert setup.calls[0].reply_to == msg["message_id"]
    assert setup.telegram.downloads == []
    assert store.posts() == []
    assert store.last_update_id() == 1


def test_too_large_gets_the_hint(setup: Setup) -> None:
    big = message(70, caption="/ingest", doc=document(size=MAX_DOWNLOAD + 1))
    setup.handle(update(1, big))
    (text,) = setup.texts()
    assert text.startswith("Die Datei ist größer als 20 MB.")
    assert setup.telegram.downloads == []
    assert setup.source.uploaded == []


def test_download_failure_is_reported_as_upload(setup: Setup, store: Store) -> None:
    setup.telegram.fail_on = "download_file"
    setup.telegram.error = TelegramError("getFile", "Bad Request: file is too big", 400)
    setup.handle(ingest_update(1))
    assert setup.texts() == [
        RECEIVED,
        "⚠️ kita-service: upload failed — telegram getFile failed 400: Bad Request: file is too big",
    ]
    assert setup.calls[1].reply_to == 101
    assert store.posts() == []
    assert store.last_update_id() == 1


def test_ingest_failure_is_reported_by_the_pipeline(setup: Setup, store: Store) -> None:
    class BrokenSource(FakeSource):
        def upload(self, local: Path, remote_path: str) -> Any:
            raise SourceError("upload: rclone failed with exit code 1")

    broken = Setup(setup.work.parent / "b", store=store, source=BrokenSource())
    broken.handle(ingest_update(1))
    assert broken.texts() == [
        RECEIVED,
        "⚠️ kita-service: upload failed — upload: rclone failed with exit code 1",
    ]
    assert broken.calls[1].reply_to == 101
    assert store.last_update_id() == 1


@pytest.mark.parametrize("text", ["/help", "/start", "/HELP@kita_bot"])
def test_help(setup: Setup, text: str) -> None:
    setup.handle(update(1, message(9, text=text)))
    (call,) = setup.calls
    assert call.text is not None
    assert call.text.startswith("Schick mir eine PDF als Datei mit der Bildunterschrift /ingest.")
    assert "/ingest force" in call.text
    assert call.reply_to == 9


@pytest.mark.parametrize("text", ["/version", "/version@kita_bot", "/VERSION some text"])
def test_version(setup: Setup, store: Store, text: str) -> None:
    setup.handle(update(1, message(9, text=text)))
    (call,) = setup.calls
    assert (call.method, call.text, call.reply_to) == (
        "sendMessage",
        f"kita-service {kita_service.__version__}",
        9,
    )
    assert store.last_update_id() == 1


def test_version_is_answered_once(tmp_path: Path, setup: Setup, store: Store) -> None:
    setup.handle(update(1, message(9, text="/version")), update(1, message(9, text="/version")))
    assert len(setup.calls) == 1
    # After a restart, the recorded update is not handled again.
    restarted = Setup(tmp_path, store=store)
    asyncio.run(restarted.bot.start())
    assert restarted.bot.offset == 2
    restarted.handle(update(1, message(9, text="/version")))
    assert restarted.methods() == []


def test_version_from_another_chat_is_ignored(setup: Setup, store: Store) -> None:
    setup.handle(update(1, message(text="/version", chat=STRANGER)))
    assert setup.calls == []
    assert store.last_update_id() is None


def test_version_custom_and_empty(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"version": "Läuft: {{ version }} ({{ date }})"}})
    s = Setup(tmp_path, store=store, config=config)
    s.handle(update(1, message(text="/version")))
    assert s.texts() == [f"Läuft: {kita_service.__version__} (14.12.2026)"]
    empty = Setup(tmp_path, store=store, config=parse_config({"bot": {"version": ""}}))
    empty.handle(update(2, message(text="/version")))
    assert empty.calls == []
    assert store.last_update_id() == 2


def test_version_answers_while_another_job_holds_the_lock(setup: Setup) -> None:
    async def go() -> None:
        async with setup.service.lock:  # an /ingest or a check is running
            task = asyncio.create_task(setup.bot.handle(update(1, message(9, text="/version"))))
            for _ in range(200):
                if setup.calls:
                    break
                await asyncio.sleep(0.01)
            assert [(c.text, c.reply_to) for c in setup.calls] == [
                (f"kita-service {kita_service.__version__}", 9)
            ]
        await task

    asyncio.run(go())


@pytest.mark.parametrize("text", ["Hallo", "/unknown", "/ingestx"])
def test_anything_else_gets_no_answer(setup: Setup, store: Store, text: str) -> None:
    setup.handle(update(1, message(text=text)))
    assert setup.calls == []
    assert store.last_update_id() == 1  # still handled, once


def test_other_chats_are_ignored(
    setup: Setup, store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="kita_service.bot")
    setup.handle(
        update(1, message(caption="/ingest geheim", doc=document(), chat=STRANGER)),
        update(2, message(text="/help", chat=STRANGER)),
    )
    assert setup.calls == []
    assert setup.telegram.downloads == []
    assert store.posts() == []
    assert store.last_update_id() is None  # nothing recorded
    assert setup.bot.offset == 3  # but acknowledged
    assert "ignoring update 1 from chat 666" in caplog.text
    assert "geheim" not in caplog.text
    assert "help" not in caplog.text


def test_empty_answer_sends_nothing(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"help": "", "received": "", "ask_for_note": False}})
    s = Setup(tmp_path, store=store, config=config)
    s.handle(update(1, message(text="/help")), ingest_update(2))
    assert s.methods() == ["sendMediaGroup", "sendDocument"]


def test_a_failing_answer_does_not_stop_the_ingest(setup: Setup, store: Store) -> None:
    setup.telegram.fail_on = "sendMessage"
    setup.telegram.error = TelegramError("sendMessage", "Bad Request")
    setup.handle(ingest_update(1))
    assert setup.methods() == ["sendMediaGroup", "sendDocument"]
    assert len(store.posts()) == 1


def test_a_failing_handler_still_counts_as_handled(
    setup: Setup, store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(command: Command) -> None:
        raise RuntimeError("bug")

    setup.bot.commands["help"] = BotCommand(broken, "Hilfe")
    setup.handle(update(1, message(text="/help")))
    assert "handling update 1 failed" in caplog.text
    assert store.last_update_id() == 1


def test_handlers_can_be_added(setup: Setup) -> None:
    """The extension points for later commands, replies and update kinds."""
    seen: list[str] = []

    async def demo(command: Command) -> None:
        seen.append(f"demo {command.args}")

    async def reply(m: Message, u: Update) -> bool:
        if m.reply_to is not None and m.reply_to.from_bot:
            seen.append(f"reply {m.text}")
            return True
        return False

    async def callback(u: Update) -> None:
        seen.append("callback")

    setup.bot.commands["demo"] = BotCommand(demo, "Vorführen")
    setup.bot.message_handlers.append(reply)
    setup.bot.update_handlers["callback_query"] = callback
    assert setup.bot.menu == [
        ("ingest", "PDF hochladen und als Beitrag zurückschicken"),
        ("check", "Ordner jetzt nach neuen PDFs durchsuchen"),
        ("help", "Kurze Anleitung"),
        ("version", "Laufende Version anzeigen"),
        ("demo", "Vorführen"),
    ]
    assert setup.bot.allowed_updates == ["message", "callback_query"]
    bot_message = message(3, text="KW 51", from_bot=True)
    tap = parse_update({"update_id": 3, "callback_query": {"id": "c", "data": "yes"}})
    assert tap is not None
    assert tap.kind == "callback_query"
    setup.handle(
        update(1, message(text="/demo now")),
        update(2, message(text="Sommerfest", reply=bot_message)),
        tap,
    )
    # A callback query has no chat in `Update.chat_id` yet (#18 adds it there), so it is
    # ignored like a message from another chat.
    assert seen == ["demo now", "reply Sommerfest"]


# --- the lock ------------------------------------------------------------------------------------


class TrackingRenderer(FakeRenderer):
    """Records when renders start and end; each takes a moment, so an overlap would show."""

    def __init__(self) -> None:
        super().__init__(2)
        self.events: list[str] = []
        self._guard = threading.Lock()

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        with self._guard:
            self.events.append(f"start {pdf.name}")
        time.sleep(0.05)
        pages = super().render(pdf, out_dir, dpi, jpeg_quality)
        with self._guard:
            self.events.append(f"end {pdf.name}")
        return pages


def test_weekly_check_and_ingest_never_overlap(tmp_path: Path, store: Store) -> None:
    slot = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)
    source = FakeSource()
    source.add("weekly.pdf", slot - timedelta(days=1), b"%PDF weekly")
    renderer = TrackingRenderer()
    s = Setup(
        tmp_path,
        store=store,
        clock=FixedClock(slot + timedelta(minutes=5)),
        source=source,
        renderer=renderer,
    )

    async def both() -> None:
        await asyncio.gather(s.service.weekly_check(s.clock.now()), s.bot.handle(ingest_update(1)))

    asyncio.run(both())
    assert sorted(renderer.events) == sorted(
        ["start weekly.pdf", "end weekly.pdf", "start Wochenplan.pdf", "end Wochenplan.pdf"]
    )
    for i in (0, 2):
        start, end = renderer.events[i], renderer.events[i + 1]
        assert start.startswith("start ")
        assert end == "end " + start.removeprefix("start ")


# --- /check --------------------------------------------------------------------------------------


class ListingSource(FakeSource):
    """Counts how often the folder is listed."""

    def __init__(self, upload_time: datetime | None = None) -> None:
        super().__init__(upload_time=upload_time)
        self.listed = 0

    def list(self, folder: str = "") -> Any:
        self.listed += 1
        return super().list(folder)


class FailingRenderer(FakeRenderer):
    """Fails to render a PDF named `fail` while `failing` is set."""

    def __init__(self, fail: str) -> None:
        super().__init__(2)
        self.fail = fail
        self.failing = True

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        if self.failing and pdf.name == self.fail:
            raise RenderError("render: pdftoppm failed")
        return super().render(pdf, out_dir, dpi, jpeg_quality)


def check_update(update_id: int, text: str = "/check", **kw: Any) -> Update:
    return update(update_id, message(200 + update_id, text=text, **kw))


def sent_pdfs(s: Setup) -> list[str]:
    return [call.files[0].name for call in s.calls if call.method == "sendDocument"]


def test_check_answer() -> None:
    nothing = CheckResult([], [], [])
    assert check_answer(nothing) == "check_nothing_new"
    posted = PostResult(FoundFile(Path("a.pdf"), "0" * 64), None, sent=True)
    assert check_answer(CheckResult([posted], [], [])) is None


def test_check_posts_every_new_file_oldest_first(tmp_path: Path, store: Store) -> None:
    source = ListingSource()
    newer = source.add("b.pdf", NOW - timedelta(days=1), b"%PDF b")
    older = source.add("a.pdf", NOW - timedelta(days=2), b"%PDF a")
    s = Setup(tmp_path, store=store, source=source)
    first = check_update(1, "/check@kita_bot")
    s.handle(first)
    # The acknowledgement first, as a reply to the command; then the posts are the answer.
    assert s.methods() == ["sendMessage"] + ["sendMediaGroup", "sendDocument"] * 2
    assert (s.calls[0].text, s.calls[0].reply_to) == (STARTED, 201)
    assert sent_pdfs(s) == ["a.pdf", "b.pdf"]
    assert s.texts() == [STARTED]
    posts = store.posts()
    assert [(p.file_name, p.source, p.completed) for p in posts] == [
        ("a.pdf", PostSource.CHECK, True),
        ("b.pdf", PostSource.CHECK, True),
    ]
    for remote_file, post in ((older, posts[0]), (newer, posts[1])):
        seen = store.seen_file(remote_file)
        assert seen is not None
        assert (seen.outcome, seen.post_id) == (SeenOutcome.POSTED, post.id)
    assert store.last_update_id() == 1

    # A second /check: nothing new, the acknowledgement and one short answer to it.
    s.handle(check_update(2))
    assert len(s.calls) == 7
    assert s.texts() == [STARTED, STARTED, NOTHING_NEW]
    assert [call.reply_to for call in s.calls[-2:]] == [202, 202]
    assert len(store.posts()) == 2

    # The same updates delivered again: nothing at all.
    listed = source.listed
    s.handle(first, check_update(2))
    assert len(s.calls) == 7
    assert source.listed == listed


def test_check_ignores_arguments(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1))
    s = Setup(tmp_path, store=store, source=source)
    s.handle(check_update(1, "/check force"))
    assert sent_pdfs(s) == ["a.pdf"]
    s.handle(check_update(2, "/check force"))
    assert s.texts() == [STARTED, STARTED, NOTHING_NEW]
    assert len(store.posts()) == 1


def test_check_from_another_chat_is_ignored(
    tmp_path: Path, store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="kita_service.bot")
    source = ListingSource()
    source.add("a.pdf", NOW - timedelta(days=1))
    s = Setup(tmp_path, store=store, source=source)
    s.handle(check_update(1, chat=STRANGER))
    assert s.calls == []
    assert source.listed == 0
    assert store.posts() == []
    assert store.last_update_id() is None
    assert s.bot.offset == 2
    assert "ignoring update 1 from chat 666" in caplog.text
    assert "/check" not in caplog.text


def test_check_failure_on_file_two_answers_and_resumes(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=2), b"%PDF a")
    b = source.add("b.pdf", NOW - timedelta(days=1), b"%PDF b")
    renderer = FailingRenderer("b.pdf")
    s = Setup(tmp_path, store=store, source=source, renderer=renderer)
    s.handle(check_update(1))
    assert sent_pdfs(s) == ["a.pdf"]
    assert s.texts() == [STARTED, "⚠️ kita-service: render failed — render: pdftoppm failed"]
    assert s.calls[-1].reply_to == 201
    assert [p.file_name for p in store.posts()] == ["a.pdf"]
    assert store.seen_file(b) is None
    assert store.last_update_id() == 1

    renderer.failing = False
    s.handle(check_update(2))
    assert sent_pdfs(s) == ["a.pdf", "b.pdf"]
    assert [p.file_name for p in store.posts()] == ["a.pdf", "b.pdf"]
    assert s.texts()[2:] == [STARTED]  # no "nothing new": a file was posted


def test_check_sees_an_ingested_file_as_sent(tmp_path: Path, store: Store) -> None:
    source = FakeSource(upload_time=NOW)
    s = Setup(tmp_path, store=store, source=source)
    s.handle(ingest_update(1))
    (uploaded,) = source.uploaded
    calls = len(s.calls)
    s.handle(check_update(2))
    assert s.texts()[-1] == NOTHING_NEW
    assert s.texts()[-2] == STARTED
    assert len(s.calls) == calls + 2
    assert len(store.posts()) == 1
    seen = store.seen_file(uploaded)
    assert seen is not None
    assert seen.outcome == SeenOutcome.SKIPPED


@pytest.mark.parametrize("with_file", [True, False])
def test_check_is_not_the_weekly_check(tmp_path: Path, store: Store, with_file: bool) -> None:
    slot = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)  # Sunday of ISO week 50
    week = IsoWeek(2026, 50)
    source = FakeSource()
    if with_file:
        source.add("a.pdf", slot - timedelta(days=1))
    s = Setup(tmp_path, store=store, clock=FixedClock(slot + timedelta(minutes=5)), source=source)
    s.handle(check_update(1))
    assert store.weekly_check(week) is None
    assert not store.nothing_new_notice_sent(week)
    assert s.texts() == ([STARTED] if with_file else [STARTED, NOTHING_NEW])

    # The scheduled check still runs at its slot, and does not post the file again.
    decision = s.service.reconcile_weekly_check()
    assert decision.action == Action.RUN
    assert store.check_completed(week)
    assert len(store.posts()) == (1 if with_file else 0)
    if with_file:
        assert s.texts() == [STARTED]  # something was posted this week: no notice
    else:
        assert s.texts() == [STARTED, NOTHING_NEW, "Diese Woche keine neue PDF gefunden."]


def test_check_weekly_check_and_ingest_never_overlap(tmp_path: Path, store: Store) -> None:
    slot = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)
    source = FakeSource(upload_time=slot)
    source.add("weekly.pdf", slot - timedelta(days=1), b"%PDF weekly")
    renderer = TrackingRenderer()
    s = Setup(
        tmp_path,
        store=store,
        clock=FixedClock(slot + timedelta(minutes=5)),
        source=source,
        renderer=renderer,
    )

    async def all_three() -> None:
        await asyncio.gather(
            s.bot.handle(check_update(1)),
            s.service.weekly_check(s.clock.now()),
            s.bot.handle(ingest_update(2)),
        )

    asyncio.run(all_three())
    # Each file is rendered once (whichever check came first posted weekly.pdf), never two at a
    # time.
    assert sorted(renderer.events) == sorted(
        ["start weekly.pdf", "end weekly.pdf", "start Wochenplan.pdf", "end Wochenplan.pdf"]
    )
    for i in (0, 2):
        start, end = renderer.events[i], renderer.events[i + 1]
        assert start.startswith("start ")
        assert end == "end " + start.removeprefix("start ")
    assert len(store.posts()) == 2


def test_check_acknowledges_while_another_job_holds_the_lock(tmp_path: Path, store: Store) -> None:
    source = ListingSource()
    source.add("a.pdf", NOW - timedelta(days=1))
    s = Setup(tmp_path, store=store, source=source)

    async def go() -> None:
        async with s.service.lock:  # an /ingest or the weekly check is running
            task = asyncio.create_task(s.bot.handle(check_update(1)))
            for _ in range(200):
                if s.calls:
                    break
                await asyncio.sleep(0.01)
            # The acknowledgement is out; the check itself waits for the lock.
            assert [(c.method, c.text, c.reply_to) for c in s.calls] == [
                ("sendMessage", STARTED, 201)
            ]
            assert source.listed == 0
            assert not task.done()
        await task

    asyncio.run(go())
    assert source.listed == 1
    assert sent_pdfs(s) == ["a.pdf"]
    assert s.texts() == [STARTED]


def test_check_without_acknowledgement(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"ask_for_note": False, "check_started": ""}})
    s = Setup(tmp_path, store=store, config=config)
    s.handle(check_update(1))
    assert s.texts() == [NOTHING_NEW]
    assert s.methods() == ["sendMessage"]


def test_check_runs_when_the_acknowledgement_fails(
    tmp_path: Path, store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1))
    s = Setup(tmp_path, store=store, source=source)
    s.telegram.fail_on = "sendMessage"
    s.telegram.error = TelegramError("sendMessage", "Bad Gateway", 502)
    s.handle(check_update(1))
    assert "could not send the answer bot.check_started" in caplog.text
    assert s.methods() == ["sendMediaGroup", "sendDocument"]
    assert sent_pdfs(s) == ["a.pdf"]
    assert [p.file_name for p in store.posts()] == ["a.pdf"]
    assert store.last_update_id() == 1


# --- the poll loop -------------------------------------------------------------------------------


def run_bot(s: Setup, until: Callable[[FakeTelegramClient], bool]) -> list[Any]:
    """Run the bot until `until(fake)` holds at a poll; the health answer at every poll."""
    snapshots: list[Any] = []

    async def go() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        health = s.service.health
        health.start(s.clock.now())
        # Only the poller is looked at here: the loop counts as ticking all along.
        health.tick_interval = timedelta(days=1)
        health.end_tick(s.clock.now(), ok=True)

        def on_poll() -> None:
            snapshots.append(check(s.service.health, s.clock.now()))
            if until(s.telegram):
                loop.call_soon_threadsafe(stop.set)

        s.telegram.on_poll = on_poll
        await asyncio.wait_for(s.bot.run(stop), timeout=10)

    asyncio.run(go())
    return snapshots


def test_poll_loop_handles_updates_and_acknowledges(setup: Setup, store: Store) -> None:
    setup.telegram.updates = [ingest_update(10), update(11, message(text="/help"))]
    run_bot(setup, lambda fake: len(fake.polls) >= 2)
    first, second = setup.telegram.polls[:2]
    assert first == (None, 50, ("message",))
    assert second[0] == 12  # both acknowledged
    assert setup.telegram.commands == [
        ("ingest", "PDF hochladen und als Beitrag zurückschicken"),
        ("check", "Ordner jetzt nach neuen PDFs durchsuchen"),
        ("help", "Kurze Anleitung"),
        ("version", "Laufende Version anzeigen"),
    ]
    assert setup.methods() == ["sendMessage", "sendMediaGroup", "sendDocument", "sendMessage"]
    assert store.last_update_id() == 11
    assert setup.service.health.last_poll == NOW


def test_poll_errors_back_off_and_recover(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    errors: list[Exception] = [TelegramError("getUpdates", "Bad Gateway", 502) for _ in range(3)]
    setup.telegram.poll_errors = errors
    snapshots = run_bot(setup, lambda fake: len(fake.polls) >= 5)
    # 5 s, 10 s, 20 s between the failed polls, on the fixed clock.
    assert setup.clock.now() == NOW + timedelta(seconds=35)
    assert caplog.text.count("polling Telegram failed: telegram getUpdates failed 502") == 3
    assert "trying again in 5s" in caplog.text
    assert "trying again in 20s" in caplog.text
    # At the 4th poll, three have failed: a warning, still up.
    fourth = snapshots[3]
    assert fourth.up
    assert fourth.warnings == ["polling Telegram fails since 0 min ago; retrying"]
    # The 5th poll comes after a successful one: recovered.
    fifth = snapshots[4]
    assert fifth.up
    assert fifth.warnings == []
    assert setup.service.health.last_poll == NOW + timedelta(seconds=35)


def test_long_poll_failure_makes_the_service_down_until_it_recovers(setup: Setup) -> None:
    setup.telegram.poll_errors = [TelegramError("getUpdates", "Unauthorized", 401)] * 7
    snapshots = run_bot(setup, lambda fake: len(fake.polls) >= 9)
    # 5 + 10 + 20 + 40 + 80 s = 155 s > 3 × 50 s.
    sixth = snapshots[5]
    assert not sixth.up
    assert sixth.reasons == ["no successful Telegram poll since the start 2 min ago"]
    assert snapshots[8].up


def test_backoff_is_capped_and_honours_retry_after(setup: Setup) -> None:
    setup.telegram.poll_errors = [
        TelegramError("getUpdates", "Too Many Requests", 429, retry_after=600),
        *[TelegramError("getUpdates", "x") for _ in range(8)],
    ]
    run_bot(setup, lambda fake: len(fake.polls) >= 10)
    # Retry-after 600 s first; then 10, 20, …, until the cap of 5 minutes.
    delays = [600, 10, 20, 40, 80, 160, 300, 300, 300]
    assert timedelta(seconds=300) == BACKOFF_MAX
    assert setup.clock.now() == NOW + timedelta(seconds=sum(delays))


def test_set_my_commands_failure_is_only_logged(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    setup.telegram.fail_on = "set_my_commands"
    setup.telegram.error = TelegramError("setMyCommands", "Bad Request")
    run_bot(setup, lambda fake: True)
    assert "could not set the bot's command menu" in caplog.text
    assert len(setup.telegram.polls) == 1


def test_stop_ends_a_poll_in_flight(setup: Setup) -> None:
    """A long poll in flight does not delay the stop."""
    release = threading.Event()

    def block() -> None:
        release.wait(5)

    setup.telegram.on_poll = block

    async def go() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(setup.bot.run(stop))
        while not setup.telegram.polls:
            await asyncio.sleep(0.001)
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(go())
    release.set()


class StoppingClock(FixedClock):
    """Sets `stop` on the `after`-th sleep."""

    def __init__(self, moment: datetime, after: int) -> None:
        super().__init__(moment)
        self.after = after
        self.sleeps = 0
        self.stop = asyncio.Event()

    async def sleep(self, delay: timedelta) -> None:
        self.sleeps += 1
        if self.sleeps >= self.after:
            self.stop.set()
        await super().sleep(delay)


def test_token_in_no_log_record_of_the_poll_loop(
    tmp_path: Path, store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    token = "123456:SECRET-token_value"

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    clock = StoppingClock(NOW, after=3)
    s = Setup(tmp_path, store=store, clock=clock)
    client = BotApiClient(token, transport=httpx.MockTransport(unreachable))
    bot = Bot(s.service, client, CHAT)
    asyncio.run(asyncio.wait_for(bot.run(clock.stop), timeout=10))
    assert clock.sleeps == 3
    assert "could not set the bot's command menu" in caplog.text
    assert caplog.text.count("polling Telegram failed: telegram getUpdates failed") == 3
    assert "cannot reach" in caplog.text
    for record in caplog.records:
        assert token not in record.getMessage()
        assert record.exc_text is None or token not in record.exc_text
    assert token not in caplog.text
