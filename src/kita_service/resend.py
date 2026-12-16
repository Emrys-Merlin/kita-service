"""Post a file of the base folder again from the chat: `/ingest` as a reply to the bot's message.

The bot's messages about a file — the question for a note, its reminder, and every message of a
post — name the file by its SHA-256 in the state database (`Store.file_of_message`). `/ingest
[force] [note]` as a reply to one of them posts that file with `resend`, taking it from the base
folder rather than from Telegram, so the Bot API's 20 MB download limit does not apply, and
uploading nothing: the file is in the folder already.

- **An open pending note** for the file (asked, unanswered, or answered and failed): the file is
  posted now with the command's note, from the kept copy under `KITA_WORK_DIR` (or fetched from
  the folder if that copy is gone), and the pending note is closed, so the tick job does not post
  it again. An unanswered question is recorded as answered by the command and loses its button.
- **Otherwise** the file is fetched from the folder by the paths it was known under
  (`Store.remote_paths`, newest first) and checked against its SHA-256: a file replaced in place
  is not the file the message is about. A file with a completed post is posted again only with
  `force` (a `forced` post); without it nothing is fetched or sent.
- **Neither** a kept copy nor the file in the folder: nothing is sent (`ResendResult.gone`).

`resend` is synchronous and runs under the service's pipeline lock, like the tick job of the
questions, so the two never post the same file twice. A failure is reported to the chat as a
reply to `reply_to` and raised as `StepFailed`; a pending note's failure is recorded on it, so
the tick job retries it after `[schedule] retry_interval`.
"""

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from kita_service.errors import FailedStep, StepFailed, failing_step
from kita_service.notes import Notes
from kita_service.notify import report_failure, run_succeeded
from kita_service.pipeline import FoundFile, PostResult, post_file
from kita_service.source import Source, sha256_file
from kita_service.store import NoteOutcome, PendingNote, PostSource

RESEND = "resend"
"""The folder under `KITA_WORK_DIR` (the fetched copies) and under the pages folder (their
pages), one subfolder per SHA-256."""

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResendResult:
    """What `resend` did. `post` None: the file is gone (no kept copy, not in the folder);
    `post.sent` False: it was posted before and `force` was not given (`post.post` is that
    post)."""

    post: PostResult | None

    @property
    def gone(self) -> bool:
        return self.post is None

    @property
    def already_sent(self) -> bool:
        return self.post is not None and not self.post.sent


def fetch_from_folder(source: Source, paths: list[str], sha256: str, dest: Path) -> Path | None:
    """Fetch the file with `sha256` from the first of `paths` (relative to the base folder) that
    holds it, into `dest`; None if none does. A path that is gone, or holds other content now,
    is skipped. `SourceError` if the remote cannot be asked."""
    for path in paths:
        if not source.exists(path):
            continue
        parent = PurePosixPath(path.strip("/")).parent
        folder = "" if str(parent) == "." else str(parent)
        wanted = path.strip("/").casefold()
        for remote in source.list(folder):
            if remote.path.strip("/").casefold() != wanted:
                continue
            local = source.copy(remote, dest)
            if sha256_file(local) == sha256:
                return local
            logger.info("%s holds other content now: not the file to post again", remote.path)
            local.unlink(missing_ok=True)
    return None


def resend(
    notes: Notes,
    source: Source,
    sha256: str,
    *,
    note: str = "",
    force: bool = False,
    reply_to: int | None = None,
) -> ResendResult:
    """Post the file with `sha256` again (see the module), with `note`.

    A failure is reported with `report_failure` as an answer to `reply_to` and raised again as
    `StepFailed`; a post that went out clears the open error messages.
    """
    try:
        result = _resend(notes, source, sha256, note=note, force=force)
    except StepFailed as failure:
        report_failure(notes.notifier, failure, reply_to=reply_to)
        raise
    if result.post is not None and result.post.sent:
        run_succeeded(notes.notifier)
    return result


def _resend(notes: Notes, source: Source, sha256: str, *, note: str, force: bool) -> ResendResult:
    p = notes.pipeline
    store = p.store
    with failing_step(FailedStep.SEND):
        pending = store.open_pending_note(sha256)
        completed = store.completed_post(sha256)
    if pending is None and completed is not None and not force:
        logger.info("%s was posted before as post %d: not again", sha256, completed.id)
        file = FoundFile(Path(completed.file_name), sha256)
        return ResendResult(PostResult(file, completed, sent=False))
    fetched = notes.work / RESEND / sha256
    try:
        local = None
        if pending is not None and Path(pending.local_path).is_file():
            local = Path(pending.local_path)
        else:
            with failing_step(FailedStep.FETCH):
                local = fetch_from_folder(source, store.remote_paths(sha256), sha256, fetched)
        if local is None:
            logger.info("%s is gone: no kept copy, not in the folder", sha256)
            return ResendResult(None)
        file = FoundFile(local, sha256)
        if pending is not None:
            return ResendResult(_post_pending(notes, pending, file, note, force=force))
        origin = completed.source if completed is not None else PostSource.CHECK
        out = notes.out / RESEND / sha256
        return ResendResult(post_file(p, file, out, note=note, force=force, source=origin))
    finally:
        shutil.rmtree(fetched, ignore_errors=True)


def _post_pending(
    notes: Notes, pending: PendingNote, file: FoundFile, note: str, *, force: bool
) -> PostResult:
    """Post the file of the open `pending` note now with `note` and close the note."""
    p = notes.pipeline
    store = p.store
    assert p.client is not None, "the dry run never asks"
    with failing_step(FailedStep.SEND):
        outcome = NoteOutcome.NOTE if note else NoteOutcome.NO_NOTE
        store.record_answer(pending.id, outcome, note, p.clock.now())
        # Only content posted in the meantime (by /ingest, say) needs `force`.
        again = force and store.completed_post(pending.sha256) is not None
    question = pending.question_message_id
    if question is not None and not pending.answered:
        try:
            p.client.remove_buttons(p.chat_id, question)
        except Exception as e:  # noqa: BLE001 - the button is a convenience
            logger.warning("could not remove the button of question %d: %s", question, e)
    try:
        result = post_file(p, file, notes.pages_folder(pending), note=note, force=again)
        assert result.post is not None
        with failing_step(FailedStep.SEND):
            store.record_note_posted(pending.id, result.post.id)
    except StepFailed:
        notes.record_failure(pending)
        raise
    shutil.rmtree(Path(pending.local_path).parent, ignore_errors=True)
    logger.info("pending note %d posted from the chat as post %d", pending.id, result.post.id)
    return result


__all__ = ["RESEND", "ResendResult", "fetch_from_folder", "resend"]
