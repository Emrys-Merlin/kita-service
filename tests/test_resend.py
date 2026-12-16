"""Sending a folder file again from the chat: a late answer retries a failed post, and `/ingest`
as a reply to the bot's messages about a file posts it from the folder (fakes, fixed clock)."""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeSource
from test_bot import NOW, Setup, document, ingest_update, message, update
from test_notes import (
    ASK,
    TOO_LATE,
    asking,
    posts,
    questions,
    reply,
    sha,
    tap,
    tick,
    weekly_check,
)

from kita_service.clock import FixedClock
from kita_service.config import parse_config
from kita_service.source import SourceError
from kita_service.store import NoteOutcome, Store
from kita_service.telegram import SentCall, TelegramError, Update

RETRY = "Der Beitrag ist noch nicht raus – ich versuche es jetzt noch einmal."
GONE = "Die Datei ist nicht mehr im Ordner."
NOT_A_PDF = (
    "Bitte schick eine PDF als Datei mit der Bildunterschrift /ingest, "
    "oder antworte mit /ingest auf eine PDF im Chat."
)
ALREADY_SENT = (
    "Diese PDF wurde schon am 14.12.2026 gesendet. Mit /ingest force schicke ich sie noch einmal."
)
DATA = b"%PDF a"
RESENDING = "Wird erneut gesendet …"


@pytest.fixture
def store() -> Any:
    with Store(":memory:") as s:
        yield s


def one_file() -> FakeSource:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), DATA)
    return source


def ingest_reply(update_id: int, replied: int, text: str = "/ingest force", **kw: Any) -> Update:
    """`text` as a reply to the bot's message `replied` (a photo, or what `kw` makes it)."""
    kw.setdefault("caption", "KW 51/2026")
    bots = message(replied, from_bot=True, **kw)
    return update(update_id, message(500 + update_id, text=text, reply=bots))


def texts_after(s: Setup, before: int) -> list[str]:
    return [c.text or "" for c in s.calls[before:] if c.method == "sendMessage"]


def posted(tmp_path: Path, store: Store, **kw: Any) -> tuple[Setup, int]:
    """A folder file asked about and posted without a note; the question's message id."""
    s = asking(tmp_path, store, kw.pop("source", None) or one_file(), **kw)
    weekly_check(s)
    (question,) = questions(s)
    q = question.message_ids[0]
    s.handle(reply(1, q, "Sommerfest"))
    assert len(posts(s)) == 1
    return s, q


def post_messages(s: Setup) -> tuple[SentCall, SentCall]:
    """The album and the PDF of the first post."""
    album = next(c for c in s.calls if c.method == "sendMediaGroup")
    pdf = next(c for c in s.calls if c.method == "sendDocument")
    return album, pdf


# --- A: a late answer -----------------------------------------------------------------------------


def test_late_answer_to_a_failed_post_retries_at_once(tmp_path: Path, store: Store) -> None:
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, one_file(), clock=clock)
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Request Entity Too Large", 413)
    s.handle(reply(1, q, "KiTa"))
    (note,) = store.open_pending_notes()
    assert (note.outcome, note.note, note.failed_at) == (NoteOutcome.NOTE, "KiTa", NOW)

    # Long before retry_interval: a second answer posts now, with the first answer's note.
    clock.set(NOW + timedelta(minutes=5))
    before = len(s.calls)
    s.handle(reply(2, q, "force KiTa"))
    new = s.calls[before:]
    assert new[0].method == "sendMessage"
    assert (new[0].text, new[0].reply_to) == (RETRY, 302)
    assert [c.method for c in new[1:]] == ["sendDocument"]  # the post resumes with the PDF
    assert store.open_pending_notes() == []
    (post,) = store.posts()
    assert post.completed
    assert "KiTa" in (posts(s)[0].caption or "")
    assert "force" not in (posts(s)[0].caption or "")

    # The next tick posts nothing; an answer now gets note_too_late.
    before = len(s.calls)
    tick(s)
    s.handle(reply(3, q, "noch mal"))
    assert texts_after(s, before) == [TOO_LATE]


def test_late_answer_whose_retry_fails_again(tmp_path: Path, store: Store) -> None:
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, one_file(), clock=clock)
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    s.handle(reply(1, q, "KiTa"))
    assert sum("send failed" in t for t in s.texts()) == 1

    # The retry fails with the same error: not reported again this week (no reply), recorded.
    clock.set(NOW + timedelta(minutes=5))
    s.telegram.fail_on = "sendDocument"
    before = len(s.calls)
    s.handle(reply(2, q, "noch mal"))
    assert texts_after(s, before) == [RETRY]
    (note,) = store.open_pending_notes()
    assert note.failed_at == NOW + timedelta(minutes=5)

    # The tick retries after retry_interval, counted from the latest failure.
    clock.set(NOW + timedelta(minutes=30))
    before = len(s.calls)
    tick(s)
    assert s.calls[before:] == []
    clock.set(NOW + timedelta(minutes=35))
    tick(s)
    assert [c.method for c in s.calls[before:]] == ["sendDocument"]
    assert store.open_pending_notes() == []


def test_late_tap_on_a_failed_post_retries(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, one_file())
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    s.handle(tap(1, q, "nonote:1"))
    before = len(s.calls)
    s.handle(tap(2, q, "nonote:1"))
    assert [c.method for c in s.calls[before:]] == [
        "answerCallbackQuery",
        "sendMessage",
        "sendDocument",
    ]
    assert store.open_pending_notes() == []


def test_empty_retry_text_still_retries(tmp_path: Path, store: Store) -> None:
    s = asking(tmp_path, store, one_file(), config=parse_config({"bot": {"note_retry": ""}}))
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    s.handle(reply(1, q, "KiTa"))
    before = len(s.calls)
    s.handle(reply(2, q, "KiTa"))
    assert [c.method for c in s.calls[before:]] == ["sendDocument"]


# --- B: /ingest as a reply to the bot's messages --------------------------------------------------


def test_ingest_force_as_a_reply_posts_again_from_the_folder(tmp_path: Path, store: Store) -> None:
    s, q = posted(tmp_path, store)
    album, pdf = post_messages(s)
    copied = len(s.source.copied)
    replies = [
        ingest_reply(2, q, "/ingest force Neu"),  # the question
        ingest_reply(3, album.message_ids[1]),  # a photo of the album
        ingest_reply(4, pdf.message_ids[0], doc=document("bot-pdf"), caption=None),  # the PDF
    ]
    for n, u in enumerate(replies, start=2):
        before = len(s.calls)
        s.handle(u)
        new = s.calls[before:]
        assert (new[0].text, new[0].reply_to) == (
            RESENDING,
            u.message.message_id if u.message else 0,
        )
        assert [c.method for c in new[1:]] == ["sendMediaGroup", "sendDocument"]
        assert len(store.posts()) == n
        assert store.posts()[-1].forced
    # Taken from the folder each time (the kept copy is gone once posted): fetched, not
    # downloaded from Telegram, and not uploaded.
    assert len(s.source.copied) == copied + 3
    assert s.source.uploaded == []
    assert s.telegram.downloads == []
    assert "Neu" in (posts(s)[1].caption or "")
    # The new post's messages count too.
    newest = posts(s)[-1].message_ids[0]
    s.handle(ingest_reply(5, newest))
    assert len(store.posts()) == 5
    # Nothing is left behind in the work folder.
    assert not (s.work / "resend").exists() or not any((s.work / "resend").iterdir())


def test_ingest_without_force_on_a_posted_file(tmp_path: Path, store: Store) -> None:
    s, q = posted(tmp_path, store)
    copied = len(s.source.copied)
    before = len(s.calls)
    s.handle(ingest_reply(2, q, "/ingest Neu"))
    assert texts_after(s, before) == [RESENDING, ALREADY_SENT]
    assert len(store.posts()) == 1
    assert len(s.source.copied) == copied  # nothing fetched


def test_ingest_as_a_reply_to_an_open_question_posts_with_its_note(
    tmp_path: Path, store: Store
) -> None:
    s = asking(tmp_path, store, one_file(), clock=FixedClock(NOW))
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    copied = len(s.source.copied)
    before = len(s.calls)
    s.handle(ingest_reply(1, q, "/ingest Sommerfest"))
    new = s.calls[before:]
    assert [c.method for c in new] == [
        "sendMessage",
        "editMessageReplyMarkup",
        "sendMediaGroup",
        "sendDocument",
    ]
    assert new[1].message_ids == (q,)
    assert "Sommerfest" in (posts(s)[0].caption or "")
    assert len(s.source.copied) == copied  # the kept copy
    assert store.open_pending_notes() == []
    note = store.pending_note(1)
    assert note is not None
    assert (note.outcome, note.note, note.post_id) == (NoteOutcome.NOTE, "Sommerfest", 1)
    (post,) = store.posts()
    assert not post.forced

    # Neither the tick (reminder, timeout) nor a late answer posts it again.
    s.clock.set(NOW + timedelta(days=1))
    before = len(s.calls)
    tick(s)
    assert s.calls[before:] == []
    s.handle(reply(2, q, "Sommerfest"))
    assert texts_after(s, before) == [TOO_LATE]
    assert len(store.posts()) == 1


def test_ingest_as_a_reply_to_the_reminder_of_a_failed_post(tmp_path: Path, store: Store) -> None:
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, one_file(), clock=clock)
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    clock.set(NOW + timedelta(hours=6))
    tick(s)
    reminder = s.calls[-1]
    assert reminder.reply_to == q
    note = store.pending_note(1)
    assert note is not None
    assert note.reminder_message_id == reminder.message_ids[0]
    # The kept copy is gone: the file comes from the folder.
    Path(note.local_path).unlink()
    copied = len(s.source.copied)
    s.handle(ingest_reply(1, reminder.message_ids[0], "/ingest", caption=None))
    assert len(posts(s)) == 1
    assert len(s.source.copied) == copied + 1
    assert store.open_pending_notes() == []


def test_failed_post_of_an_open_question_is_retried_by_the_tick(
    tmp_path: Path, store: Store
) -> None:
    clock = FixedClock(NOW)
    s = asking(tmp_path, store, one_file(), clock=clock)
    weekly_check(s)
    q = questions(s)[0].message_ids[0]
    s.telegram.fail_on = "sendDocument"
    s.telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    s.handle(ingest_reply(1, q, "/ingest KiTa"))
    errors = [c for c in s.calls if c.method == "sendMessage" and "send failed" in (c.text or "")]
    assert [e.reply_to for e in errors] == [501]
    (note,) = store.open_pending_notes()
    assert (note.outcome, note.note, note.failed_at) == (NoteOutcome.NOTE, "KiTa", NOW)
    clock.set(NOW + timedelta(minutes=30))
    before = len(s.calls)
    tick(s)
    assert [c.method for c in s.calls[before:]] == ["sendDocument"]
    assert store.open_pending_notes() == []


def test_file_gone(tmp_path: Path, store: Store) -> None:
    s, q = posted(tmp_path, store)
    s.source.files.clear()
    before = len(s.calls)
    s.handle(ingest_reply(2, q))
    assert texts_after(s, before) == [RESENDING, GONE]
    assert len(store.posts()) == 1


def test_file_replaced_in_place_is_gone(tmp_path: Path, store: Store) -> None:
    s, q = posted(tmp_path, store)
    s.source.files.clear()
    s.source.add("a.pdf", NOW, b"%PDF other")
    before = len(s.calls)
    s.handle(ingest_reply(2, q))
    assert texts_after(s, before) == [RESENDING, GONE]


def test_file_moved_is_found_under_an_older_path(tmp_path: Path, store: Store) -> None:
    """The newest known path holds other content; an older one still holds the file."""
    s, q = posted(tmp_path, store)
    s.source.files.clear()
    s.source.add("a.pdf", NOW, b"%PDF other")
    s.source.add("2026-KW51_a.pdf", NOW, DATA)
    store.record_upload(sha(DATA), "2026-KW51_a.pdf", NOW - timedelta(days=7))
    s.handle(ingest_reply(2, q))
    assert len(store.posts()) == 2


def test_folder_failure_is_reported(tmp_path: Path, store: Store) -> None:
    class Broken(FakeSource):
        broken = False

        def exists(self, remote_path: str) -> bool:
            if self.broken:
                raise SourceError("list: rclone failed")
            return super().exists(remote_path)

    source = Broken()
    source.add("a.pdf", NOW - timedelta(days=1), DATA)
    s, q = posted(tmp_path, store, source=source)
    source.broken = True
    before = len(s.calls)
    s.handle(ingest_reply(2, q))
    texts = texts_after(s, before)
    assert texts[0] == RESENDING
    assert "fetch failed" in texts[1]
    assert len(store.posts()) == 1


def test_reply_to_an_unrelated_message_is_not_a_pdf(tmp_path: Path, store: Store) -> None:
    s, _ = posted(tmp_path, store)
    before = len(s.calls)
    s.handle(ingest_reply(2, 999, caption=None, text="/ingest force"))
    s.handle(update(3, message(503, text="/ingest force", reply=message(77, text="Hallo"))))
    assert texts_after(s, before) == [NOT_A_PDF, NOT_A_PDF]


def test_without_questions_a_post_can_be_sent_again(tmp_path: Path, store: Store) -> None:
    """With ask_for_note off the folder check posts at once; its messages count all the same."""
    s = Setup(tmp_path, store=store, source=one_file())
    weekly_check(s)
    album, _ = post_messages(s)
    s.handle(ingest_reply(1, album.message_ids[0]))
    assert len(store.posts()) == 2
    assert s.calls[-1].method == "sendDocument"


def test_ingested_file_is_sent_again_from_the_folder(tmp_path: Path, store: Store) -> None:
    s = Setup(tmp_path, store=store, config=parse_config({"bot": {"ask_for_note": False}}))
    s.handle(ingest_update(1))
    assert len(s.source.uploaded) == 1
    _, pdf = post_messages(s)
    s.handle(ingest_reply(2, pdf.message_ids[0], doc=document("bot-pdf"), caption=None))
    assert len(store.posts()) == 2
    assert len(s.source.uploaded) == 1  # not uploaded again
    assert s.telegram.downloads == ["file-1"]  # only the first ingest downloaded
    assert store.posts()[-1].source == store.posts()[0].source


def test_restart_does_not_handle_the_reply_twice(tmp_path: Path, store: Store) -> None:
    s, q = posted(tmp_path, store)
    u = ingest_reply(2, q)
    s.handle(u)
    assert len(store.posts()) == 2
    again = Setup(tmp_path, store=store, config=ASK, source=s.source)

    async def restart() -> None:
        await again.bot.start()
        await again.bot.handle(u)

    asyncio.run(restart())
    assert len(store.posts()) == 2
    assert again.calls == []


def test_empty_resend_received_sends_no_first_answer(tmp_path: Path, store: Store) -> None:
    config = parse_config({"bot": {"resend_received": ""}})
    s, q = posted(tmp_path, store, config=config)
    before = len(s.calls)
    s.handle(ingest_reply(2, q))
    assert [c.method for c in s.calls[before:]] == ["sendMediaGroup", "sendDocument"]
    assert len(store.posts()) == 2
