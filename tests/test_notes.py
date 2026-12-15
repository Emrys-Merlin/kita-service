"""Asking for a note before the folder check posts a file (fakes, fixed clock)."""

import asyncio
import hashlib
import io
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeRenderer, FakeSource
from PIL import Image
from test_bot import (
    CHAT,
    NOTHING_NEW,
    NOW,
    STRANGER,
    Setup,
    check_update,
    ingest_update,
    message,
    update,
)

from kita_service.bot import check_answer
from kita_service.clock import FixedClock, IsoWeek
from kita_service.config import parse_config
from kita_service.notes import Notes, callback_data, parse_callback_data
from kita_service.pipeline import CheckResult, FoundFile
from kita_service.store import NoteOutcome, SeenOutcome, Store
from kita_service.telegram import SentCall, TelegramError, Update, parse_update

ASK = parse_config({})  # ask_for_note is on by default: reminder after 6h, timeout after 12h
W50 = IsoWeek(2026, 50)  # the week of the Sunday slot before NOW (Monday, ISO week 51)
QUESTION_A = (
    "Neue Datei: a (2 Seiten). Antworte auf diese Nachricht mit einer Notiz, oder tippe auf "
    "„Ohne Notiz“."
)
TOO_LATE = "Diese Datei wurde schon gesendet."
TOAST = "Wird ohne Notiz gesendet."
REMINDER = "Noch keine Antwort – ohne Notiz wird die Datei in 6 Stunden gesendet."


@pytest.fixture
def store() -> Any:
    with Store(":memory:") as s:
        yield s


def two_files() -> FakeSource:
    source = FakeSource()
    source.add("b.pdf", NOW - timedelta(days=1), b"%PDF b")
    source.add("a.pdf", NOW - timedelta(days=2), b"%PDF a")
    return source


def asking(tmp_path: Path, store: Store, source: FakeSource, **kw: Any) -> Setup:
    return Setup(tmp_path, store=store, config=kw.pop("config", ASK), source=source, **kw)


def questions(s: Setup) -> list[SentCall]:
    return [c for c in s.calls if c.method == "sendPhoto" and c.buttons]


def posts(s: Setup) -> list[SentCall]:
    """The first message of each post (the one with the caption)."""
    return [c for c in s.calls if c.method == "sendMediaGroup"]


def reply(update_id: int, question: int, text: str, chat: str = CHAT) -> Update:
    asked = message(question, chat=chat, caption="Neue Datei", from_bot=True)
    return update(update_id, message(300 + update_id, chat=chat, text=text, reply=asked))


def tap(update_id: int, question: int, data: str, chat: str = CHAT) -> Update:
    parsed = parse_update(
        {
            "update_id": update_id,
            "callback_query": {
                "id": f"query-{update_id}",
                "from": {"id": int(chat), "is_bot": False, "first_name": "Op"},
                "message": message(question, chat=chat, caption="Neue Datei", from_bot=True),
                "chat_instance": "1",
                "data": data,
            },
        }
    )
    assert parsed is not None
    return parsed


def weekly_check(s: Setup) -> None:
    s.service.reconcile_weekly_check()


def tick(s: Setup) -> None:
    """One tick of the service: every tick job (the weekly check and the questions)."""
    asyncio.run(s.service.tick())


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- asking --------------------------------------------------------------------------------------


def test_weekly_check_asks_once_per_file_oldest_first_and_posts_nothing(
    tmp_path: Path, store: Store
) -> None:
    source = two_files()
    s = asking(tmp_path, store, source)
    weekly_check(s)
    q1, q2 = questions(s)
    assert s.methods() == ["sendPhoto", "sendPhoto"]  # no post, no notice
    assert q1.caption == QUESTION_A
    assert q2.caption is not None
    assert q2.caption.startswith("Neue Datei: b (2 Seiten).")
    assert q1.buttons == (("Ohne Notiz", "nonote:1"),)
    assert q2.buttons == (("Ohne Notiz", "nonote:2"),)
    pages = s.work / "pages" / "notes"
    assert q1.files == (pages / sha(b"%PDF a") / "page-1.jpg",)
    assert q2.files == (pages / sha(b"%PDF b") / "page-1.jpg",)
    # The week's check is complete: every new file was asked about.
    assert store.check_completed(W50)
    assert store.posts() == []
    notes = store.open_pending_notes()
    assert [(n.remote_path, n.question_message_id, n.pages) for n in notes] == [
        ("a.pdf", q1.message_ids[0], 2),
        ("b.pdf", q2.message_ids[0], 2),
    ]
    for note in notes:
        assert note.asked_at == NOW
        assert (note.outcome, note.reminded_at, note.post_id) == (None, None, None)
        # Kept in a folder of its own until it is posted.
        assert Path(note.local_path) == s.work / "notes" / note.sha256 / Path(note.local_path).name
        assert Path(note.local_path).is_file()
    for remote_file in source.files:
        seen = store.seen_file(remote_file)
        assert seen is not None
        assert (seen.outcome, seen.post_id) == (SeenOutcome.ASKED, None)

    # The next ticks neither ask again nor post.
    tick(s)
    assert s.methods() == ["sendPhoto", "sendPhoto"]


class StampableRenderer(FakeRenderer):
    """Writes real (tiny) JPEGs, so the stamp can draw on them."""

    def __init__(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (200, 280), "white").save(buffer, "JPEG")
        super().__init__(2, buffer.getvalue())


def test_question_page_is_stamped(tmp_path: Path, store: Store) -> None:
    config = parse_config({"stamp": {"enabled": True}})
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    s = asking(tmp_path, store, source, config=config, renderer=StampableRenderer())
    weekly_check(s)
    (question,) = questions(s)
    assert question.files[0].read_bytes() != StampableRenderer().image


def test_answers_post_with_and_without_note(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, two_files())
    weekly_check(s)
    q1, q2 = (q.message_ids[0] for q in questions(s))
    before = len(s.calls)

    # A text reply to question 2: file 2 with that note; its button goes.
    s.handle(reply(1, q2, "  Sommerfest "))
    new = s.calls[before:]
    assert [c.method for c in new] == ["editMessageReplyMarkup", "sendMediaGroup", "sendDocument"]
    assert new[0].message_ids == (q2,)
    assert new[1].caption == "KW 51/2026 Sommerfest"
    assert new[2].files[0].name == "b.pdf"
    note2 = store.pending_note(2)
    assert note2 is not None
    assert (note2.outcome, note2.note, note2.answered_at) == (NoteOutcome.NOTE, "Sommerfest", NOW)
    assert note2.post_id == store.posts()[0].id
    assert not Path(note2.local_path).exists()

    # A tap on question 1: a short notice, the button goes, file 1 without a note.
    before = len(s.calls)
    s.handle(tap(2, q1, "nonote:1"))
    new = s.calls[before:]
    assert [c.method for c in new] == [
        "answerCallbackQuery",
        "editMessageReplyMarkup",
        "sendMediaGroup",
        "sendDocument",
    ]
    assert (new[0].callback_query_id, new[0].text) == ("query-2", TOAST)
    assert new[1].message_ids == (q1,)
    assert new[2].caption == "KW 51/2026"
    assert new[3].files[0].name == "a.pdf"
    note1 = store.pending_note(1)
    assert note1 is not None
    assert (note1.outcome, note1.note) == (NoteOutcome.NO_NOTE, "")
    assert store.open_pending_notes() == []
    assert [p.completed for p in store.posts()] == [True, True]

    # A second answer to either question: "too late", nothing posted.
    before = len(s.calls)
    s.handle(reply(3, q1, "Doch eine Notiz"), tap(4, q2, "nonote:2"))
    new = s.calls[before:]
    assert [c.method for c in new] == ["sendMessage", "answerCallbackQuery", "sendMessage"]
    assert (new[0].text, new[0].reply_to) == (TOO_LATE, 303)
    assert (new[1].callback_query_id, new[1].text) == ("query-4", None)
    assert (new[2].text, new[2].reply_to) == (TOO_LATE, q2)
    assert len(store.posts()) == 2
    assert store.last_update_id() == 4

    # The ticks after it have nothing to do.
    tick(s)
    assert len(s.calls) == before + 3


def test_reply_to_another_message_is_not_a_note(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, two_files())
    weekly_check(s)
    before = len(s.calls)
    s.handle(reply(1, 999, "Sommerfest"), tap(2, 999, "something else"))
    # The unknown button is answered (so the phone stops waiting), nothing else.
    assert [c.method for c in s.calls[before:]] == ["answerCallbackQuery"]
    assert all(not n.answered for n in store.open_pending_notes())


def test_a_tap_on_an_unknown_question_only_stops_the_spinner(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, two_files())
    weekly_check(s)
    before = len(s.calls)
    s.handle(tap(1, 1, "nonote:99"))
    assert [c.method for c in s.calls[before:]] == ["answerCallbackQuery"]


# --- no answer -----------------------------------------------------------------------------------


def test_reminder_then_timeout_also_across_a_restart(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, source, clock=clock)
    weekly_check(s)
    (question,) = questions(s)
    q = question.message_ids[0]

    clock.set(NOW + timedelta(hours=5, minutes=59))
    tick(s)
    assert s.methods() == ["sendPhoto"]

    # One reminder at note_reminder_after, as a reply to the question; a tick late still says
    # "6 Stunden".
    clock.set(NOW + timedelta(hours=6, seconds=30))
    tick(s)
    assert s.methods() == ["sendPhoto", "sendMessage"]
    assert (s.calls[-1].text, s.calls[-1].reply_to) == (REMINDER, q)
    clock.set(NOW + timedelta(hours=7))
    tick(s)
    assert s.methods() == ["sendPhoto", "sendMessage"]

    # A restart: a new service and bot on the same state. No second reminder.
    restarted = asking(tmp_path, store, source, clock=clock)
    clock.set(NOW + timedelta(hours=11, minutes=59))
    tick(restarted)
    assert restarted.calls == []

    # The timeout: the post without a note; the button goes.
    clock.set(NOW + timedelta(hours=12))
    tick(restarted)
    assert restarted.methods() == ["editMessageReplyMarkup", "sendMediaGroup", "sendDocument"]
    assert restarted.calls[0].message_ids == (q,)
    assert restarted.calls[1].caption == "KW 51/2026"
    (note,) = (store.pending_note(1),)
    assert note is not None
    assert (note.outcome, note.note) == (NoteOutcome.TIMEOUT, "")
    assert note.reminded_at == NOW + timedelta(hours=6, seconds=30)
    assert note.post_id is not None

    # An answer after the timeout is too late.
    restarted.handle(tap(1, q, "nonote:1"))
    assert restarted.methods()[-2:] == ["answerCallbackQuery", "sendMessage"]
    assert restarted.texts() == [TOO_LATE]
    assert len(store.posts()) == 1


def test_down_past_the_timeout_posts_without_a_reminder(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, source, clock=clock)
    weekly_check(s)
    clock.set(NOW + timedelta(days=1))
    restarted = asking(tmp_path, store, source, clock=clock)
    tick(restarted)
    assert restarted.methods() == ["editMessageReplyMarkup", "sendMediaGroup", "sendDocument"]


def test_empty_reminder_text_sends_none(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"note_reminder": ""}})
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, source, clock=clock, config=config)
    weekly_check(s)
    clock.set(NOW + timedelta(hours=6))
    tick(s)
    assert s.methods() == ["sendPhoto"]
    note = store.pending_note(1)
    assert note is not None
    assert note.reminded_at == NOW + timedelta(hours=6)


# --- other chats ---------------------------------------------------------------------------------


def test_answers_from_another_chat_are_ignored(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, two_files())
    weekly_check(s)
    q1, q2 = (q.message_ids[0] for q in questions(s))
    before = len(s.calls)
    s.handle(reply(1, q2, "Sommerfest", chat=STRANGER), tap(2, q1, "nonote:1", chat=STRANGER))
    assert s.calls[before:] == []
    assert all(not n.answered for n in store.open_pending_notes())
    assert store.last_update_id() is None


def test_a_tap_counts_as_from_the_chat_of_its_message() -> None:
    assert tap(1, 5, "nonote:1").chat_id == CHAT
    assert tap(1, 5, "nonote:1", chat=STRANGER).chat_id == STRANGER
    query = tap(1, 5, "nonote:1").callback_query
    assert query is not None
    assert query.message is not None
    assert (query.id, query.data, query.message.message_id) == ("query-1", "nonote:1", 5)
    bare = parse_update({"update_id": 2, "callback_query": {"id": "x"}})
    assert bare is not None
    assert (bare.kind, bare.chat_id) == ("callback_query", None)
    odd = parse_update({"update_id": 3, "callback_query": {"id": 7}})
    assert odd is not None
    assert odd.callback_query is None


# --- the same content, files already sent ---------------------------------------------------------


def test_same_content_under_a_second_name_is_asked_about_once(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    first = source.add("a.pdf", NOW - timedelta(days=2), b"%PDF a")
    s = asking(tmp_path, store, source)
    weekly_check(s)
    assert len(questions(s)) == 1
    # The same content under another name, found by a later /check: no second question.
    second = source.add("a-copy.pdf", NOW - timedelta(days=1), b"%PDF a")
    s.handle(check_update(1))
    assert len(questions(s)) == 1
    assert len(store.open_pending_notes()) == 1
    for remote_file in (first, second):
        seen = store.seen_file(remote_file)
        assert seen is not None
        assert seen.outcome == SeenOutcome.ASKED
    # /check says it asked (the question is the one already open).
    assert s.texts()[-1].startswith("Eine neue Datei gefunden.")


def test_ingested_file_is_skipped_as_before(tmp_path: Path, store: Store) -> None:
    source = FakeSource(upload_time=NOW - timedelta(minutes=5))
    s = asking(tmp_path, store, source)
    s.handle(ingest_update(1))  # posts right away: /ingest never asks
    assert questions(s) == []
    assert len(posts(s)) == 1
    s.handle(check_update(2))
    assert questions(s) == []
    assert s.texts()[-1] == NOTHING_NEW
    (uploaded,) = source.uploaded
    seen = store.seen_file(uploaded)
    assert seen is not None
    assert seen.outcome == SeenOutcome.SKIPPED


def test_content_posted_while_the_question_is_open(tmp_path: Path, store: Store) -> None:
    """The same PDF was posted another way (/ingest) before the answer: nothing is sent again."""
    source = FakeSource()
    source.add("Wochenplan.pdf", NOW - timedelta(days=1), b"%PDF-1.4 Wochenplan")
    s = asking(tmp_path, store, source)
    weekly_check(s)
    (question,) = questions(s)
    s.handle(ingest_update(1))  # the same bytes (test_bot's PDF)
    assert len(posts(s)) == 1
    before = len(s.calls)
    s.handle(reply(2, question.message_ids[0], "Sommerfest"))
    new = s.calls[before:]
    assert [c.method for c in new] == ["editMessageReplyMarkup", "sendMessage"]
    assert (new[1].text, new[1].reply_to) == (TOO_LATE, question.message_ids[0])
    assert len(store.posts()) == 1
    assert store.open_pending_notes() == []


# --- /check --------------------------------------------------------------------------------------


def test_check_asks_and_says_so(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, two_files())
    s.handle(check_update(1))
    assert s.methods() == ["sendMessage", "sendPhoto", "sendPhoto", "sendMessage"]
    assert s.texts() == [
        "Suche nach neuen Dateien …",
        "2 neue Dateien gefunden. Die Beiträge kommen, sobald du die Fragen dazu beantwortet hast.",
    ]
    assert s.calls[-1].reply_to == 201
    # /check is not the week's check.
    assert store.weekly_check(W50) is None
    # The weekly check finds the files seen: no second question, no "nothing new" notice.
    weekly_check(s)
    assert store.check_completed(W50)
    assert s.methods() == ["sendMessage", "sendPhoto", "sendPhoto", "sendMessage"]


def test_check_answer_counts_files_asked_about() -> None:
    file = FoundFile(Path("a.pdf"), "0" * 64)
    assert check_answer(CheckResult([], [], [], [file])) == "check_asked"
    config = parse_config({})
    assert config.bot.check_asked.render({"count": 1}) == (
        "Eine neue Datei gefunden. Der Beitrag kommt, sobald du die Frage dazu beantwortet hast."
    )


def test_weekly_check_that_asked_sends_no_nothing_new_notice(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    s = asking(tmp_path, store, source)
    weekly_check(s)
    check = store.weekly_check(W50)
    assert check is not None
    assert (check.completed_at, check.posted, check.notice_sent_at) == (NOW, 0, None)


# --- asking off ----------------------------------------------------------------------------------


def test_ask_for_note_false_posts_right_away(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"ask_for_note": False}})
    s = asking(tmp_path, store, two_files(), config=config)
    assert s.bot.allowed_updates == ["message"]
    assert s.service.notes is None
    weekly_check(s)
    assert s.methods() == ["sendMediaGroup", "sendDocument"] * 2
    assert questions(s) == []
    assert store.open_pending_notes() == []


def test_asking_listens_for_button_taps(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, FakeSource())
    assert s.bot.allowed_updates == ["message", "callback_query"]
    assert isinstance(s.service.notes, Notes)
    assert s.service.note_questions in s.service.jobs


# --- failures ------------------------------------------------------------------------------------


def test_failed_question_is_reported_and_retried_once(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, source, clock=clock)
    store.record_check_completed(W50, NOW, 0)  # only /check and the retry ask here
    s.telegram.fail_on = "sendPhoto"
    s.telegram.error = TelegramError("sendPhoto", "Bad Gateway", 502)
    s.handle(check_update(1))
    # Reported as an answer to /check; the file stays unseen, the question unsent.
    assert s.methods() == ["sendMessage", "sendMessage"]  # the acknowledgement, the report
    assert "send failed" in s.texts()[1]
    assert [call.reply_to for call in s.calls] == [201, 201]
    (note,) = store.open_pending_notes()
    assert (note.asked, note.failed_at) == (False, NOW)

    # The loop retries it after retry_interval, once.
    clock.set(NOW + timedelta(minutes=29))
    tick(s)
    assert questions(s) == []
    clock.set(NOW + timedelta(minutes=30))
    tick(s)
    assert len(questions(s)) == 1
    clock.set(NOW + timedelta(minutes=31))
    tick(s)
    s.handle(check_update(2))
    assert len(questions(s)) == 1
    (note,) = store.open_pending_notes()
    assert (note.asked, note.failed_at) == (True, None)


def test_failed_post_is_reported_to_the_question_and_retried(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, source, clock=clock)
    weekly_check(s)
    (question,) = questions(s)
    q = question.message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    s.handle(reply(1, q, "Sommerfest"))
    errors = [c for c in s.calls if c.method == "sendMessage"]
    assert len(errors) == 1
    assert errors[0].reply_to == q
    assert "send failed" in (errors[0].text or "")
    (note,) = store.open_pending_notes()
    assert (note.outcome, note.failed_at) == (NoteOutcome.NOTE, NOW)

    # Retried by the loop after retry_interval: the post resumes with the PDF, the caption is
    # not sent again, and the button is not removed twice.
    clock.set(NOW + timedelta(minutes=30))
    before = len(s.calls)
    tick(s)
    assert [c.method for c in s.calls[before:]] == ["sendDocument"]
    assert store.open_pending_notes() == []
    assert [p.completed for p in store.posts()] == [True]


def test_failed_button_removal_still_posts(tmp_path: Path, store: Store) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    s = asking(tmp_path, store, source)
    weekly_check(s)
    s.telegram.fail_on = "editMessageReplyMarkup"
    s.telegram.error = TelegramError("editMessageReplyMarkup", "message is not modified", 400)
    s.handle(tap(1, questions(s)[0].message_ids[0], "nonote:1"))
    assert len(posts(s)) == 1


# --- helpers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [("nonote:7", 7), ("nonote:", None), ("nonote:x", None), ("other:1", None), (None, None)],
)
def test_parse_callback_data(data: str | None, expected: int | None) -> None:
    assert parse_callback_data(data) == expected


def test_callback_data_fits_telegram() -> None:
    assert callback_data(7) == "nonote:7"
    assert len(callback_data(2**63).encode()) <= 64
