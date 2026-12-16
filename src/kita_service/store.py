"""The state database: SQLite, so nothing is ever sent twice and a half-sent post can resume.

The store holds

- the **seen files**: every remote file the folder check looked at, identified by its listing
  entry (path, size, modification time), with its SHA-256 and what became of it;
- the **posts**: one row per post of a PDF, identified by the PDF's SHA-256 (not by week: several
  posts in one ISO week are normal), started and completed;
- the **sent messages** of each post, one row per step (`album:1`, `document`, …), recorded right
  after Telegram confirmed it, so a post that failed halfway resumes with the next step;
- the **weekly checks**: one row per ISO week, for the schedule and the "nothing new" notice;
- the **service state**: when `run` first ran, so a new installation does not report weeks
  from before it as missed;
- the **error notifications**: every error message sent to the chat, so the same error is not
  sent again in the same ISO week until a run succeeds;
- the **uploads**: every ingested PDF uploaded to the base folder, so retrying an ingest whose
  post failed does not upload the same file a second time;
- the **Telegram updates**: every update the bot handled, so a restart never handles one twice;
- the **pending notes**: every file the folder check asked the operator about (a note for its
  post), with the question, the answer and the post, so a restart neither asks twice nor
  forgets the reminder and the timeout.

The bot finds the file one of its own messages is about — a question for a note, its reminder, or
any message of a post — with `file_of_message`, and where that file is in the base folder with
`remote_paths`, so `/ingest` as a reply to such a message can post it again.

Every moment is stored as ISO 8601 text in UTC, so text order is time order. The schema is
described in `docs/reference/state-database.md`; a test keeps the two in step.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Self

from kita_service.clock import IsoWeek, to_utc
from kita_service.source import RemoteFile


class StoreError(Exception):
    """The state database cannot be opened or is newer than this version supports."""


class SeenOutcome(StrEnum):
    """What became of a seen remote file. An open set: later features add values."""

    POSTED = "posted"
    """Posted by the check (or by `once --force`)."""
    SKIPPED = "skipped"
    """Not posted: a completed post with the same SHA-256 already existed."""
    ASKED = "asked"
    """Not posted yet: the operator was asked for a note; the post follows the answer."""


class NoteOutcome(StrEnum):
    """How a question for a note was answered."""

    NOTE = "note"
    """A text reply: the note."""
    NO_NOTE = "no_note"
    """The button "no note"."""
    TIMEOUT = "timeout"
    """No answer within `bot.note_timeout`: posted without a note."""


class PostSource(StrEnum):
    """What started a post."""

    CHECK = "check"
    """The folder check (`once`, the schedule) or `once --pdf`."""
    INGEST = "ingest"
    """A PDF the operator sent in (`/ingest`, `kita-service ingest`)."""


@dataclass(frozen=True, slots=True)
class SeenFile:
    path: str
    size: int
    mod_time: datetime
    first_seen_at: datetime
    sha256: str
    outcome: SeenOutcome
    post_id: int | None


@dataclass(frozen=True, slots=True)
class Post:
    id: int
    sha256: str
    file_name: str
    source: PostSource
    week: IsoWeek
    """The ISO week the post was started in (config timezone). Informational, not a key."""
    started_at: datetime
    completed_at: datetime | None
    forced: bool

    @property
    def completed(self) -> bool:
        return self.completed_at is not None


@dataclass(frozen=True, slots=True)
class SentStep:
    """One sent step of a post: its key (`album:1`, …) and the Telegram message ids."""

    post_id: int
    step: str
    message_ids: tuple[int, ...]
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class WeeklyCheck:
    week: IsoWeek
    last_attempt_at: datetime | None
    completed_at: datetime | None
    posted: int | None
    """How many files the completed check posted."""
    notice_sent_at: datetime | None
    notice_message_id: int | None
    missed_reported_at: datetime | None = None
    """When the check was reported as missed: its catch-up window ended before it completed."""


@dataclass(frozen=True, slots=True)
class ErrorNotification:
    """One error message sent to the chat."""

    id: int
    week: IsoWeek
    step: str
    error: str
    """The error text as it went into the message: one line, shortened, secrets removed."""
    sent_at: datetime
    message_id: int
    reply_to: int | None
    resolved_at: datetime | None
    """When a later run succeeded; from then on the same error is sent again."""


@dataclass(frozen=True, slots=True)
class Upload:
    """One ingested PDF uploaded to the base folder."""

    id: int
    sha256: str
    path: str
    """Where it was uploaded, relative to the base folder."""
    uploaded_at: datetime


@dataclass(frozen=True, slots=True)
class PendingNote:
    """A file the folder check asked the operator about: the question, its answer, its post."""

    id: int
    sha256: str
    remote_path: str | None
    local_path: str
    """The kept copy of the PDF, until it is posted."""
    created_at: datetime
    pages: int | None
    question_message_id: int | None
    asked_at: datetime | None
    reminded_at: datetime | None
    answered_at: datetime | None
    note: str | None
    outcome: NoteOutcome | None
    failed_at: datetime | None
    """When sending the question, the reminder or the post last failed; cleared on success."""
    post_id: int | None
    reminder_message_id: int | None = None
    """The reminder's message, once it is sent (empty for a reminder sent before schema 8, or
    for an empty reminder text)."""

    @property
    def asked(self) -> bool:
        return self.asked_at is not None

    @property
    def answered(self) -> bool:
        return self.outcome is not None

    @property
    def done(self) -> bool:
        return self.post_id is not None


# Migration i brings the schema from user_version i to i + 1. Only ever append.
_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE posts (
        id           INTEGER PRIMARY KEY,
        sha256       TEXT NOT NULL,
        file_name    TEXT NOT NULL,
        source       TEXT NOT NULL,
        iso_year     INTEGER NOT NULL,
        iso_week     INTEGER NOT NULL,
        started_at   TEXT NOT NULL,
        completed_at TEXT,
        forced       INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX posts_sha256 ON posts (sha256);
    CREATE INDEX posts_week ON posts (iso_year, iso_week);
    CREATE TABLE messages (
        post_id     INTEGER NOT NULL REFERENCES posts (id),
        step        TEXT NOT NULL,
        message_ids TEXT NOT NULL,
        sent_at     TEXT NOT NULL,
        PRIMARY KEY (post_id, step)
    );
    CREATE TABLE seen_files (
        path          TEXT NOT NULL,
        size          INTEGER NOT NULL,
        mod_time      TEXT NOT NULL,
        first_seen_at TEXT NOT NULL,
        sha256        TEXT NOT NULL,
        outcome       TEXT NOT NULL,
        post_id       INTEGER REFERENCES posts (id),
        PRIMARY KEY (path, size, mod_time)
    );
    CREATE TABLE weekly_checks (
        iso_year          INTEGER NOT NULL,
        iso_week          INTEGER NOT NULL,
        last_attempt_at   TEXT,
        completed_at      TEXT,
        posted            INTEGER,
        notice_sent_at    TEXT,
        notice_message_id INTEGER,
        PRIMARY KEY (iso_year, iso_week)
    );
    """,
    """
    CREATE TABLE error_notifications (
        id          INTEGER PRIMARY KEY,
        iso_year    INTEGER NOT NULL,
        iso_week    INTEGER NOT NULL,
        step        TEXT NOT NULL,
        error       TEXT NOT NULL,
        sent_at     TEXT NOT NULL,
        message_id  INTEGER NOT NULL,
        reply_to    INTEGER,
        resolved_at TEXT
    );
    CREATE INDEX error_notifications_key
        ON error_notifications (iso_year, iso_week, step, error);
    """,
    """
    ALTER TABLE weekly_checks ADD COLUMN missed_reported_at TEXT;
    """,
    """
    CREATE TABLE service_state (
        id           INTEGER PRIMARY KEY CHECK (id = 1),
        first_run_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE uploads (
        id          INTEGER PRIMARY KEY,
        sha256      TEXT NOT NULL,
        path        TEXT NOT NULL,
        uploaded_at TEXT NOT NULL
    );
    CREATE INDEX uploads_sha256 ON uploads (sha256);
    """,
    """
    CREATE TABLE telegram_updates (
        update_id  INTEGER PRIMARY KEY,
        kind       TEXT NOT NULL,
        handled_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE pending_notes (
        id                  INTEGER PRIMARY KEY,
        sha256              TEXT NOT NULL,
        remote_path         TEXT,
        local_path          TEXT NOT NULL,
        created_at          TEXT NOT NULL,
        pages               INTEGER,
        question_message_id INTEGER,
        asked_at            TEXT,
        reminded_at         TEXT,
        answered_at         TEXT,
        note                TEXT,
        outcome             TEXT,
        failed_at           TEXT,
        post_id             INTEGER REFERENCES posts (id)
    );
    CREATE INDEX pending_notes_sha256 ON pending_notes (sha256);
    CREATE INDEX pending_notes_question ON pending_notes (question_message_id);
    """,
    """
    ALTER TABLE pending_notes ADD COLUMN reminder_message_id INTEGER;
    """,
)

SCHEMA_VERSION = len(_MIGRATIONS)


def _utc(moment: datetime) -> str:
    """Serialise as UTC, so stored timestamps sort chronologically as text."""
    return to_utc(moment).isoformat()


def _moment(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


class Store:
    """SQLite-backed state at `path`; pass `":memory:"` for a throwaway database.

    `Store.snapshot(path)` opens an in-memory copy instead, for `--dry-run`: the file is only
    read (and not created if missing), and nothing written to the copy reaches it.
    """

    def __init__(self, path: str | Path, *, _conn: sqlite3.Connection | None = None) -> None:
        try:
            # The service runs the pipeline in a worker thread, one at a time (under its lock).
            self._conn = _conn or sqlite3.connect(path, autocommit=True, check_same_thread=False)
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except sqlite3.Error as e:
            raise StoreError(f"state database {path}: {e}") from e

    @classmethod
    def snapshot(cls, path: str | Path) -> Self:
        """An in-memory copy of the database at `path` (empty if there is no file)."""
        conn = sqlite3.connect(":memory:", autocommit=True, check_same_thread=False)
        file = Path(path)
        if str(path) != ":memory:" and file.exists():
            try:
                source = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)
                try:
                    source.backup(conn)
                finally:
                    source.close()
            except sqlite3.Error as e:
                conn.close()
                raise StoreError(f"state database {path}: {e}") from e
        return cls(path, _conn=conn)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def schema_version(self) -> int:
        (version,) = self._conn.execute("PRAGMA user_version").fetchone()
        return version

    def _migrate(self) -> None:
        version = self.schema_version
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"database schema version {version} is newer than supported ({SCHEMA_VERSION})"
            )
        for target, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            # executescript commits on its own, so wrap the migration explicitly.
            self._conn.executescript(f"BEGIN; {script}; PRAGMA user_version = {target}; COMMIT;")

    # Seen files

    def seen_file(self, remote_file: RemoteFile) -> SeenFile | None:
        """The record of this listing entry (path, size, modification time), if seen before.

        A file replaced in place (same path, other size or time) is a different entry: unseen.
        """
        row = self._conn.execute(
            f"SELECT {_SEEN_COLUMNS} FROM seen_files WHERE path = ? AND size = ? AND mod_time = ?",
            (remote_file.path, remote_file.size, _utc(remote_file.mod_time)),
        ).fetchone()
        return None if row is None else _seen(row)

    def record_seen(
        self,
        remote_file: RemoteFile,
        sha256: str,
        outcome: SeenOutcome,
        at: datetime,
        post_id: int | None = None,
    ) -> SeenFile:
        """Record `remote_file` as seen. Seen again (e.g. `--force`), the outcome and post are
        updated and `first_seen_at` is kept."""
        self._conn.execute(
            "INSERT INTO seen_files"
            " (path, size, mod_time, first_seen_at, sha256, outcome, post_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (path, size, mod_time) DO UPDATE SET"
            " sha256 = excluded.sha256, outcome = excluded.outcome, post_id = excluded.post_id",
            (
                remote_file.path,
                remote_file.size,
                _utc(remote_file.mod_time),
                _utc(at),
                sha256,
                outcome.value,
                post_id,
            ),
        )
        seen = self.seen_file(remote_file)
        assert seen is not None
        return seen

    # Posts

    def start_post(
        self,
        *,
        sha256: str,
        file_name: str,
        source: PostSource,
        week: IsoWeek,
        started_at: datetime,
        forced: bool = False,
    ) -> Post:
        cursor = self._conn.execute(
            "INSERT INTO posts (sha256, file_name, source, iso_year, iso_week, started_at, forced)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sha256, file_name, source.value, week.year, week.week, _utc(started_at), int(forced)),
        )
        assert cursor.lastrowid is not None
        return self._post(cursor.lastrowid)

    def complete_post(self, post_id: int, at: datetime) -> Post:
        """Mark the post as completed: every step is sent. Keeps an earlier completion time."""
        self._conn.execute(
            "UPDATE posts SET completed_at = coalesce(completed_at, ?) WHERE id = ?",
            (_utc(at), post_id),
        )
        return self._post(post_id)

    def post(self, post_id: int) -> Post | None:
        row = self._conn.execute(
            f"SELECT {_POST_COLUMNS} FROM posts WHERE id = ?", (post_id,)
        ).fetchone()
        return None if row is None else _post(row)

    def completed_post(self, sha256: str) -> Post | None:
        """The first completed post of the PDF with this SHA-256 (any source), if any."""
        row = self._conn.execute(
            f"SELECT {_POST_COLUMNS} FROM posts"
            " WHERE sha256 = ? AND completed_at IS NOT NULL ORDER BY completed_at, id LIMIT 1",
            (sha256,),
        ).fetchone()
        return None if row is None else _post(row)

    def incomplete_post(self, sha256: str) -> Post | None:
        """The latest started but not completed post of the PDF with this SHA-256, if any."""
        row = self._conn.execute(
            f"SELECT {_POST_COLUMNS} FROM posts"
            " WHERE sha256 = ? AND completed_at IS NULL ORDER BY id DESC LIMIT 1",
            (sha256,),
        ).fetchone()
        return None if row is None else _post(row)

    def posts(self) -> list[Post]:
        """Every post, oldest first."""
        rows = self._conn.execute(f"SELECT {_POST_COLUMNS} FROM posts ORDER BY id").fetchall()
        return [_post(row) for row in rows]

    def has_completed_post_in_week(self, week: IsoWeek) -> bool:
        """Whether any post (any source) started in `week` has completed."""
        row = self._conn.execute(
            "SELECT 1 FROM posts WHERE iso_year = ? AND iso_week = ? AND completed_at IS NOT NULL",
            (week.year, week.week),
        ).fetchone()
        return row is not None

    def _post(self, post_id: int) -> Post:
        post = self.post(post_id)
        if post is None:
            raise KeyError(f"no post {post_id}")
        return post

    # Sent messages

    def record_step(
        self, post_id: int, step: str, message_ids: Sequence[int], at: datetime
    ) -> SentStep:
        """Record that `step` of the post was sent (call right after Telegram confirmed it)."""
        ids = tuple(message_ids)
        self._conn.execute(
            "INSERT INTO messages (post_id, step, message_ids, sent_at) VALUES (?, ?, ?, ?)",
            (post_id, step, json.dumps(list(ids)), _utc(at)),
        )
        return SentStep(post_id, step, ids, to_utc(at))

    def post_by_message(self, message_id: int) -> Post | None:
        """The post one of whose sent messages is `message_id` (a photo of an album, the PDF, a
        notice), if any."""
        row = self._conn.execute(
            f"SELECT {_POST_COLUMNS} FROM posts WHERE id IN ("
            " SELECT m.post_id FROM messages AS m, json_each(m.message_ids) AS j"
            " WHERE j.value = ?) ORDER BY id DESC LIMIT 1",
            (message_id,),
        ).fetchone()
        return None if row is None else _post(row)

    def file_of_message(self, message_id: int) -> str | None:
        """The SHA-256 of the file the bot's message `message_id` is about: the question for a
        note or its reminder, or any message of a post. None for any other message."""
        pending = self.pending_note_by_message(message_id)
        if pending is not None:
            return pending.sha256
        post = self.post_by_message(message_id)
        return None if post is None else post.sha256

    def remote_paths(self, sha256: str) -> list[str]:
        """Every path in the base folder a file with this SHA-256 was known under — asked about,
        uploaded by an ingest, or seen by the folder check — newest first, without repeats."""
        rows = self._conn.execute(
            "SELECT path FROM ("
            " SELECT remote_path AS path, created_at AS at FROM pending_notes"
            "  WHERE sha256 = ? AND remote_path IS NOT NULL"
            " UNION ALL SELECT path, uploaded_at FROM uploads WHERE sha256 = ?"
            " UNION ALL SELECT path, first_seen_at FROM seen_files WHERE sha256 = ?"
            ") ORDER BY at DESC",
            (sha256, sha256, sha256),
        ).fetchall()
        return list(dict.fromkeys(path for (path,) in rows))

    def sent_steps(self, post_id: int) -> dict[str, SentStep]:
        """The sent steps of the post, by step key, in the order they were sent."""
        rows = self._conn.execute(
            "SELECT post_id, step, message_ids, sent_at FROM messages"
            " WHERE post_id = ? ORDER BY sent_at, rowid",
            (post_id,),
        ).fetchall()
        return {
            step: SentStep(pid, step, tuple(json.loads(ids)), datetime.fromisoformat(sent_at))
            for pid, step, ids, sent_at in rows
        }

    # Weekly checks

    def weekly_check(self, week: IsoWeek) -> WeeklyCheck | None:
        row = self._conn.execute(
            "SELECT iso_year, iso_week, last_attempt_at, completed_at, posted, notice_sent_at,"
            " notice_message_id, missed_reported_at FROM weekly_checks"
            " WHERE iso_year = ? AND iso_week = ?",
            (week.year, week.week),
        ).fetchone()
        if row is None:
            return None
        year, number, attempt, completed, posted, notice, notice_id, missed = row
        return WeeklyCheck(
            IsoWeek(year, number),
            _moment(attempt),
            _moment(completed),
            posted,
            _moment(notice),
            notice_id,
            _moment(missed),
        )

    def check_completed(self, week: IsoWeek) -> bool:
        """Whether the weekly check for `week` has completed."""
        check = self.weekly_check(week)
        return check is not None and check.completed_at is not None

    def last_check_attempt(self, week: IsoWeek) -> datetime | None:
        """When the weekly check for `week` was last attempted; None if never."""
        check = self.weekly_check(week)
        return None if check is None else check.last_attempt_at

    def record_check_attempt(self, week: IsoWeek, at: datetime) -> None:
        """Record that the weekly check for `week` started (whether or not it succeeds)."""
        self._upsert_week(week, last_attempt_at=_utc(at))

    def record_check_completed(self, week: IsoWeek, at: datetime, posted: int) -> None:
        """Record that the weekly check for `week` completed, having posted `posted` files."""
        self._conn.execute(
            "INSERT INTO weekly_checks (iso_year, iso_week, last_attempt_at, completed_at, posted)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (iso_year, iso_week) DO UPDATE SET"
            " last_attempt_at = coalesce(last_attempt_at, excluded.last_attempt_at),"
            " completed_at = excluded.completed_at, posted = excluded.posted",
            (week.year, week.week, _utc(at), _utc(at), posted),
        )

    def nothing_new_notice_sent(self, week: IsoWeek) -> bool:
        """Whether the "nothing new" notice for `week` was sent."""
        check = self.weekly_check(week)
        return check is not None and check.notice_sent_at is not None

    def record_nothing_new_notice(self, week: IsoWeek, at: datetime, message_id: int) -> None:
        self._upsert_week(week, notice_sent_at=_utc(at), notice_message_id=message_id)

    def record_missed_reported(self, week: IsoWeek, at: datetime) -> None:
        """Record that the check for `week` was reported as missed (its catch-up window ended)."""
        self._upsert_week(week, missed_reported_at=_utc(at))

    def _upsert_week(self, week: IsoWeek, **values: str | int) -> None:
        columns = list(values)  # only the fixed keyword names above, never user input
        self._conn.execute(
            f"INSERT INTO weekly_checks (iso_year, iso_week, {', '.join(columns)})"
            f" VALUES (?, ?, {', '.join('?' for _ in columns)})"
            " ON CONFLICT (iso_year, iso_week) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in columns),
            (week.year, week.week, *values.values()),
        )

    # Service state

    def first_run(self) -> datetime | None:
        """When `run` first ran against this database; None if it never did."""
        row = self._conn.execute("SELECT first_run_at FROM service_state WHERE id = 1").fetchone()
        return None if row is None else _moment(row[0])

    def record_first_run(self, at: datetime) -> None:
        """Record `at` as the first run, unless one is recorded already."""
        self._conn.execute(
            "INSERT INTO service_state (id, first_run_at) VALUES (1, ?) ON CONFLICT DO NOTHING",
            (_utc(at),),
        )

    # Uploads

    def record_upload(self, sha256: str, path: str, at: datetime) -> Upload:
        """Record that the PDF with this SHA-256 was uploaded to `path` (right after rclone)."""
        cursor = self._conn.execute(
            "INSERT INTO uploads (sha256, path, uploaded_at) VALUES (?, ?, ?)",
            (sha256, path, _utc(at)),
        )
        assert cursor.lastrowid is not None
        upload = self._upload("WHERE id = ?", (cursor.lastrowid,))
        assert upload is not None
        return upload

    def last_upload(self, sha256: str) -> Upload | None:
        """The latest upload of the PDF with this SHA-256, if any."""
        return self._upload("WHERE sha256 = ?", (sha256,))

    def _upload(self, where: str, params: tuple) -> Upload | None:
        row = self._conn.execute(
            f"SELECT id, sha256, path, uploaded_at FROM uploads {where} ORDER BY id DESC LIMIT 1",
            params,
        ).fetchone()
        if row is None:
            return None
        upload_id, sha256, path, uploaded_at = row
        return Upload(upload_id, sha256, path, datetime.fromisoformat(uploaded_at))

    # Telegram updates

    def last_update_id(self) -> int | None:
        """The highest update id the bot handled, if any."""
        row = self._conn.execute("SELECT MAX(update_id) FROM telegram_updates").fetchone()
        return None if row is None else row[0]

    def record_update(self, update_id: int, kind: str, at: datetime) -> None:
        """Record that the bot handled the update `update_id` (of `kind`) at `at`. Recording the
        same update again changes nothing."""
        self._conn.execute(
            "INSERT INTO telegram_updates (update_id, kind, handled_at) VALUES (?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            (update_id, kind, _utc(at)),
        )

    # Pending notes

    def create_pending_note(
        self, sha256: str, remote_path: str | None, local_path: str, at: datetime
    ) -> PendingNote:
        """A new pending note for the PDF with this SHA-256, not asked yet."""
        cursor = self._conn.execute(
            "INSERT INTO pending_notes (sha256, remote_path, local_path, created_at)"
            " VALUES (?, ?, ?, ?)",
            (sha256, remote_path, local_path, _utc(at)),
        )
        assert cursor.lastrowid is not None
        return self._pending_note(cursor.lastrowid)

    def pending_note(self, note_id: int) -> PendingNote | None:
        rows = self._pending_notes("WHERE id = ?", (note_id,))
        return rows[0] if rows else None

    def pending_note_by_question(self, message_id: int) -> PendingNote | None:
        """The pending note whose question is the message `message_id`, if any."""
        rows = self._pending_notes("WHERE question_message_id = ?", (message_id,))
        return rows[0] if rows else None

    def pending_note_by_message(self, message_id: int) -> PendingNote | None:
        """The pending note whose question or reminder is the message `message_id`, if any."""
        rows = self._pending_notes(
            "WHERE question_message_id = ? OR reminder_message_id = ?", (message_id, message_id)
        )
        return rows[-1] if rows else None

    def open_pending_note(self, sha256: str) -> PendingNote | None:
        """The pending note of the PDF with this SHA-256 that is not posted yet, if any."""
        rows = self._pending_notes("WHERE sha256 = ? AND post_id IS NULL", (sha256,))
        return rows[0] if rows else None

    def open_pending_notes(self) -> list[PendingNote]:
        """Every pending note that is not posted yet, oldest first."""
        return self._pending_notes("WHERE post_id IS NULL", ())

    def record_question(self, note_id: int, message_id: int, pages: int, at: datetime) -> None:
        """Record the question as sent (call right after Telegram confirmed it)."""
        self._conn.execute(
            "UPDATE pending_notes SET question_message_id = ?, pages = ?, asked_at = ?,"
            " failed_at = NULL WHERE id = ?",
            (message_id, pages, _utc(at), note_id),
        )

    def record_reminder(self, note_id: int, at: datetime, message_id: int | None = None) -> None:
        """Record the reminder as sent (`message_id` None: the text was empty, nothing sent)."""
        self._conn.execute(
            "UPDATE pending_notes SET reminded_at = ?, reminder_message_id = ?, failed_at = NULL"
            " WHERE id = ?",
            (_utc(at), message_id, note_id),
        )

    def record_answer(self, note_id: int, outcome: NoteOutcome, note: str, at: datetime) -> bool:
        """Record the answer, unless the question already has one. True if it was recorded."""
        cursor = self._conn.execute(
            "UPDATE pending_notes SET outcome = ?, note = ?, answered_at = ?"
            " WHERE id = ? AND outcome IS NULL AND post_id IS NULL",
            (outcome.value, note, _utc(at), note_id),
        )
        return cursor.rowcount == 1

    def record_note_failure(self, note_id: int, at: datetime) -> None:
        """Sending the question, the reminder or the post failed at `at`."""
        self._conn.execute(
            "UPDATE pending_notes SET failed_at = ? WHERE id = ?", (_utc(at), note_id)
        )

    def record_note_posted(self, note_id: int, post_id: int) -> None:
        """The file is posted (or was found posted already) as `post_id`: the note is done."""
        self._conn.execute(
            "UPDATE pending_notes SET post_id = ?, failed_at = NULL WHERE id = ?",
            (post_id, note_id),
        )

    def _pending_note(self, note_id: int) -> PendingNote:
        note = self.pending_note(note_id)
        if note is None:
            raise KeyError(f"no pending note {note_id}")
        return note

    def _pending_notes(self, where: str, params: tuple) -> list[PendingNote]:
        rows = self._conn.execute(
            f"SELECT {_NOTE_COLUMNS} FROM pending_notes {where} ORDER BY id", params
        ).fetchall()
        return [_pending(row) for row in rows]

    # Error notifications

    def error_notified(self, week: IsoWeek, step: str, error: str) -> bool:
        """Whether this error of `step` was sent in `week` and no run has succeeded since."""
        row = self._conn.execute(
            "SELECT 1 FROM error_notifications WHERE iso_year = ? AND iso_week = ?"
            " AND step = ? AND error = ? AND resolved_at IS NULL",
            (week.year, week.week, step, error),
        ).fetchone()
        return row is not None

    def record_error_notification(
        self,
        week: IsoWeek,
        step: str,
        error: str,
        at: datetime,
        message_id: int,
        reply_to: int | None = None,
    ) -> ErrorNotification:
        """Record an error message sent to the chat (call right after Telegram confirmed it)."""
        cursor = self._conn.execute(
            "INSERT INTO error_notifications"
            " (iso_year, iso_week, step, error, sent_at, message_id, reply_to)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (week.year, week.week, step, error, _utc(at), message_id, reply_to),
        )
        assert cursor.lastrowid is not None
        (notification,) = self._error_notifications("WHERE id = ?", (cursor.lastrowid,))
        return notification

    def resolve_error_notifications(self, at: datetime) -> int:
        """A run succeeded: errors sent before may be sent again. The number of records closed."""
        cursor = self._conn.execute(
            "UPDATE error_notifications SET resolved_at = ? WHERE resolved_at IS NULL",
            (_utc(at),),
        )
        return cursor.rowcount

    def error_notifications(self) -> list[ErrorNotification]:
        """Every recorded error message, oldest first."""
        return self._error_notifications("", ())

    def _error_notifications(self, where: str, params: tuple) -> list[ErrorNotification]:
        rows = self._conn.execute(
            "SELECT id, iso_year, iso_week, step, error, sent_at, message_id, reply_to,"
            f" resolved_at FROM error_notifications {where} ORDER BY id",
            params,
        ).fetchall()
        return [
            ErrorNotification(
                row_id,
                IsoWeek(year, week),
                step,
                error,
                datetime.fromisoformat(sent_at),
                message_id,
                reply_to,
                _moment(resolved),
            )
            for row_id, year, week, step, error, sent_at, message_id, reply_to, resolved in rows
        ]


_SEEN_COLUMNS = "path, size, mod_time, first_seen_at, sha256, outcome, post_id"
_POST_COLUMNS = (
    "id, sha256, file_name, source, iso_year, iso_week, started_at, completed_at, forced"
)

_NOTE_COLUMNS = (
    "id, sha256, remote_path, local_path, created_at, pages, question_message_id, asked_at,"
    " reminded_at, answered_at, note, outcome, failed_at, post_id, reminder_message_id"
)


def _pending(row: tuple) -> PendingNote:
    (
        note_id,
        sha256,
        remote_path,
        local_path,
        created,
        pages,
        question,
        asked,
        reminded,
        answered,
        note,
        outcome,
        failed,
        post_id,
        reminder,
    ) = row
    return PendingNote(
        note_id,
        sha256,
        remote_path,
        local_path,
        datetime.fromisoformat(created),
        pages,
        question,
        _moment(asked),
        _moment(reminded),
        _moment(answered),
        note,
        None if outcome is None else NoteOutcome(outcome),
        _moment(failed),
        post_id,
        reminder,
    )


def _seen(row: tuple) -> SeenFile:
    path, size, mod_time, first_seen_at, sha256, outcome, post_id = row
    return SeenFile(
        path,
        size,
        datetime.fromisoformat(mod_time),
        datetime.fromisoformat(first_seen_at),
        sha256,
        SeenOutcome(outcome),
        post_id,
    )


def _post(row: tuple) -> Post:
    post_id, sha256, file_name, source, year, week, started, completed, forced = row
    return Post(
        post_id,
        sha256,
        file_name,
        PostSource(source),
        IsoWeek(year, week),
        datetime.fromisoformat(started),
        _moment(completed),
        bool(forced),
    )


__all__ = [
    "SCHEMA_VERSION",
    "ErrorNotification",
    "NoteOutcome",
    "PendingNote",
    "Post",
    "PostSource",
    "SeenFile",
    "SeenOutcome",
    "SentStep",
    "Store",
    "StoreError",
    "Upload",
    "WeeklyCheck",
]
