"""Asking for a note before posting a file the folder check found.

With `[bot] ask_for_note` on and the bot running, the folder check (the weekly one and `/check`)
does not post a new file. It keeps the file in `KITA_WORK_DIR/notes/<sha256>/`, records a
**pending note** in the state database and sends the operator one **question** per file,
oldest first: page 1 as a photo (stamped if the stamp is on), the caption `[bot] note_question`
and one inline button `[bot] no_note_button`, whose `callback_data` is `nonote:<id>`.

The answer is a text reply to the question (the note) or a tap on the button (no note); the bot
hands it to `Notes.answer` and then `Notes.finish`, which removes the button and posts the file
with the note. Without an answer, `Notes.reconcile` — a tick job of the service, so it also works
after a restart — sends one reminder after `[bot] note_reminder_after` and posts without a note
after `[bot] note_timeout`, both counted from the question. It also retries a question or a post
that failed, `[schedule] retry_interval` after the failure.

Every function here is synchronous and runs under the service's pipeline lock.
"""

import logging
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from kita_service.errors import FailedStep, StepFailed, failing_step
from kita_service.notify import Notifier, report_failure, run_succeeded
from kita_service.pipeline import (
    CheckResult,
    FoundFile,
    Pipeline,
    find_new_files,
    post_file,
    prepare,
)
from kita_service.post import Kind
from kita_service.source import Source
from kita_service.store import NoteOutcome, PendingNote, SeenOutcome, Store
from kita_service.templates import (
    check_caption,
    german_duration,
    template_values,
    time_values,
)

NOTES = "notes"
"""The folder under `KITA_WORK_DIR` (the kept PDFs) and under the pages folder (their pages)."""
CALLBACK_PREFIX = "nonote:"
"""The `callback_data` of the "no note" button: this prefix and the pending note's id."""

logger = logging.getLogger(__name__)


def callback_data(note_id: int) -> str:
    """The `callback_data` of the "no note" button of the pending note `note_id`."""
    return f"{CALLBACK_PREFIX}{note_id}"


def parse_callback_data(data: str | None) -> int | None:
    """The pending note's id in a button's `callback_data`, or None if it is not ours."""
    if data is None or not data.startswith(CALLBACK_PREFIX):
        return None
    rest = data.removeprefix(CALLBACK_PREFIX)
    return int(rest) if rest.isdigit() else None


@dataclass(frozen=True)
class Answer:
    """What became of an answer: `note` is the pending note (None if unknown), `accepted` False
    if the question already had an answer (or timed out)."""

    note: PendingNote | None
    accepted: bool


@dataclass
class Notes:
    """The questions for a note, their answers, reminders and timeouts."""

    pipeline: Pipeline
    notifier: Notifier
    work: Path
    """`KITA_WORK_DIR`: the PDFs are kept in `work/notes/<sha256>/`."""
    out: Path
    """The pages folder: a file's pages are rendered to `out/notes/<sha256>/`."""

    @property
    def store(self) -> Store:
        return self.pipeline.store

    # --- the check ----------------------------------------------------------------------------

    def check(self, source: Source) -> CheckResult:
        """The folder check, asking instead of posting: one question per new file, oldest first.

        A new file whose SHA-256 already has an open pending note (the same content under a
        second name, or a file whose question failed before) is not asked about again; only a
        question that was never sent is sent now. Each file is recorded as seen (`asked`) once its
        question is out. A failure stops the check as `StepFailed`: the files before it stay
        asked, the failed one stays unseen.
        """
        p = self.pipeline
        found = find_new_files(p, source, self.work)
        asked: list[FoundFile] = []
        for file in found.new:
            self.ask_file(file)
            asked.append(file)
        return CheckResult([], list(found.already_sent), found.seen, asked)

    def ask_file(self, file: FoundFile) -> PendingNote:
        """Keep `file`, record its pending note and send the question, unless its SHA-256 already
        has an open pending note; then record the remote file as seen (`asked`)."""
        store = self.store
        now = self.pipeline.clock.now()
        note = store.open_pending_note(file.sha256)
        if note is None:
            with failing_step(FailedStep.FETCH):
                local = self._keep(file)
                remote = file.remote.path if file.remote else None
                note = store.create_pending_note(file.sha256, remote, str(local), now)
        else:
            self.pipeline.echo(f"{file.name}: a question about the same content is pending")
        if not note.asked:
            note = self.ask(note)
        if file.remote is not None:
            with failing_step(FailedStep.SEND):
                store.record_seen(file.remote, file.sha256, SeenOutcome.ASKED, now)
        return note

    def _keep(self, file: FoundFile) -> Path:
        """Move the fetched copy into a folder of its own, so a later file of the same name
        does not overwrite it before it is posted."""
        folder = self.work / NOTES / file.sha256
        folder.mkdir(parents=True, exist_ok=True)
        kept = folder / file.local.name
        if file.local.resolve() != kept.resolve():
            shutil.move(file.local, kept)
        return kept

    # --- the question -------------------------------------------------------------------------

    def ask(self, note: PendingNote) -> PendingNote:
        """Render the file, send the question and record it. A failure is recorded on the
        pending note (for the retry) and raised as `StepFailed`."""
        p = self.pipeline
        config = p.config
        assert p.client is not None, "the dry run never asks"
        try:
            local = Path(note.local_path)
            steps = prepare(p, local, self.pages_folder(note))
            pages = [f for step in steps if step.kind is not Kind.DOCUMENT for f in step.files]
            now = p.clock.now()
            with failing_step(FailedStep.MESSAGE):
                values = template_values(
                    now, config.timezone, file_name=local.stem, pages=len(pages)
                )
                caption = check_caption(
                    config.bot.note_question.render(values), config.bot.note_question.where
                )
                button = config.bot.no_note_button.render(values)
            with failing_step(FailedStep.SEND):
                message_id = p.client.send_photo(
                    p.chat_id, pages[0], caption, [(button, callback_data(note.id))]
                )
                self.store.record_question(note.id, message_id, len(pages), p.clock.now())
        except StepFailed:
            self.record_failure(note)
            raise
        p.echo(f"Asked for a note on {local.name} (question {message_id})")
        logger.info("asked for a note on %s (sha256 %s)", local.name, note.sha256)
        return self._reload(note)

    # --- answers ------------------------------------------------------------------------------

    def answer(self, note_id: int, outcome: NoteOutcome, note: str = "") -> Answer:
        """Record the answer to the question of the pending note `note_id`. Only the first answer
        counts: a later one (or one after the timeout) is not `accepted`."""
        pending = self.store.pending_note(note_id)
        if pending is None:
            return Answer(None, accepted=False)
        accepted = self.store.record_answer(note_id, outcome, note, self.pipeline.clock.now())
        if accepted:
            logger.info("pending note %d answered: %s", note_id, outcome)
        return Answer(self._reload(pending), accepted)

    def retry(self, note_id: int, reply_to: int | None = None) -> PendingNote | None:
        """A late answer to an answered question whose post is not out (it failed, say): send
        `bot.note_retry` as a reply to `reply_to` (the late answer) and post now, with the note of
        the first answer, without waiting for `[schedule] retry_interval`.

        A failure is reported like any other (not as a reply, so the week's error dedup applies)
        and retried by the tick job after `retry_interval` as before. The pending note, or None
        if unknown; nothing is done for one that is posted or not answered.
        """
        pending = self.store.pending_note(note_id)
        if pending is None or pending.done or not pending.answered:
            return pending
        logger.info("pending note %d: a late answer, posting now", note_id)
        self.send_text("note_retry", reply_to)
        return self.finish(note_id, reply=False)

    def finish(self, note_id: int, *, reply: bool = True) -> PendingNote | None:
        """Remove the question's button and post the answered file with its note.

        A failure is recorded on the pending note and reported with `report_failure` — with
        `reply` as an answer to the question — and not raised: the tick job retries it. If the
        same content was posted in the meantime (by `/ingest`, say), nothing is sent and the
        operator is told so (`bot.note_too_late`). The pending note, or None if unknown.
        """
        p = self.pipeline
        pending = self.store.pending_note(note_id)
        if pending is None or pending.done or not pending.answered:
            return pending
        assert p.client is not None, "the dry run never asks"
        question = pending.question_message_id
        if question is not None and pending.failed_at is None:
            try:
                p.client.remove_buttons(p.chat_id, question)
            except Exception as e:  # noqa: BLE001 - the button is a convenience
                logger.warning("could not remove the button of question %d: %s", question, e)
        local = Path(pending.local_path)
        file = FoundFile(local, pending.sha256)
        try:
            result = post_file(p, file, self.pages_folder(pending), note=pending.note or "")
        except StepFailed as failure:
            self.record_failure(pending)
            report_failure(self.notifier, failure, reply_to=question if reply else None)
            return self._reload(pending)
        assert result.post is not None
        self.store.record_note_posted(pending.id, result.post.id)
        shutil.rmtree(local.parent, ignore_errors=True)
        if result.sent:
            logger.info(
                "pending note %d posted as post %d (%s)",
                pending.id,
                result.post.id,
                pending.outcome,
            )
        else:
            logger.info("pending note %d: the same content was already posted", pending.id)
            self.send_text("note_too_late", question)
        run_succeeded(self.notifier)
        return self._reload(pending)

    # --- the tick job -------------------------------------------------------------------------

    def reconcile(self) -> None:
        """Look at every open pending note: ask, remind, time out or post, whatever is due.

        A pending note whose last attempt failed waits `[schedule] retry_interval`. One that
        fails does not stop the others.
        """
        for pending in self.store.open_pending_notes():
            try:
                self._reconcile(pending)
            except Exception:
                logger.exception("pending note %d: failed; trying again later", pending.id)

    def _reconcile(self, pending: PendingNote) -> None:
        p = self.pipeline
        config = p.config
        now = p.clock.now()
        if pending.failed_at is not None and now < (
            pending.failed_at + config.schedule.retry_interval
        ):
            return
        first_failure = pending.failed_at is None
        if not pending.asked:
            try:
                self.ask(pending)
            except StepFailed as failure:
                report_failure(self.notifier, failure)
            return
        if not pending.answered:
            assert pending.asked_at is not None
            if now >= pending.asked_at + config.bot.note_timeout:
                if self.store.record_answer(pending.id, NoteOutcome.TIMEOUT, "", now):
                    logger.info("pending note %d: no answer, posting without a note", pending.id)
                    self.finish(pending.id, reply=first_failure)
            elif pending.reminded_at is None and now >= (
                pending.asked_at + config.bot.note_reminder_after
            ):
                self.remind(pending, now, reply=first_failure)
            return
        self.finish(pending.id, reply=first_failure)

    def remind(self, pending: PendingNote, now: datetime, *, reply: bool = True) -> None:
        """Send the one reminder, as a reply to the question, and record it. An empty
        `bot.note_reminder` sends nothing but still counts."""
        p = self.pipeline
        config = p.config
        assert p.client is not None
        assert pending.asked_at is not None
        remaining = pending.asked_at + config.bot.note_timeout - now
        question = pending.question_message_id
        try:
            with failing_step(FailedStep.MESSAGE):
                values = template_values(
                    now,
                    config.timezone,
                    file_name=Path(pending.local_path).stem,
                    pages=pending.pages or 0,
                ) | {"remaining": german_duration(remaining)}
                text = config.bot.note_reminder.render(values)
            message_id = None
            if text:
                with failing_step(FailedStep.SEND):
                    message_id = p.client.send_message(p.chat_id, text, question)
        except StepFailed as failure:
            self.record_failure(pending)
            report_failure(self.notifier, failure, reply_to=question if reply else None)
            return
        self.store.record_reminder(pending.id, now, message_id)
        logger.info("pending note %d: reminder sent", pending.id)

    def send_text(self, key: str, reply_to: int | None) -> None:
        """Send the bot's text `key` (time variables only) through the pipeline's client, as a
        reply to `reply_to`. An empty text sends nothing; a failure is only logged."""
        p = self.pipeline
        assert p.client is not None
        try:
            text = p.config.bot.text(key).render(time_values(p.clock.now(), p.config.timezone))
            if text:
                p.client.send_message(p.chat_id, text, reply_to)
        except Exception as e:  # noqa: BLE001 - only an answer
            logger.error("could not send bot.%s: %s", key, e)  # noqa: TRY400

    # --- helpers ------------------------------------------------------------------------------

    def pages_folder(self, pending: PendingNote) -> Path:
        return self.out / NOTES / pending.sha256

    def record_failure(self, pending: PendingNote) -> None:
        try:
            self.store.record_note_failure(pending.id, self.pipeline.clock.now())
        except Exception:
            logger.exception("could not record the failure of pending note %d", pending.id)

    def _reload(self, pending: PendingNote) -> PendingNote:
        fresh = self.store.pending_note(pending.id)
        assert fresh is not None
        return fresh


__all__ = [
    "CALLBACK_PREFIX",
    "NOTES",
    "Answer",
    "Notes",
    "callback_data",
    "parse_callback_data",
]
