import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from kita_service.clock import IsoWeek
from kita_service.source import RemoteFile
from kita_service.store import (
    _MIGRATIONS,
    SCHEMA_VERSION,
    PostSource,
    SeenOutcome,
    Store,
    StoreError,
)

T0 = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)
WEEK = IsoWeek(2026, 51)
SHA = "a" * 64


def remote(path: str = "a.pdf", size: int = 3, mod_time: datetime = T0) -> RemoteFile:
    return RemoteFile(name=path, path=path, size=size, mod_time=mod_time)


def tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    return [name for (name,) in rows]


def test_migrates_empty_db(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    with Store(db) as store:
        assert store.schema_version == SCHEMA_VERSION
    conn = sqlite3.connect(db)
    assert tables(conn) == [
        "error_notifications",
        "messages",
        "pending_notes",
        "posts",
        "seen_files",
        "service_state",
        "telegram_updates",
        "uploads",
        "weekly_checks",
    ]
    conn.close()


def test_migrations_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    with Store(db) as store:
        store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
    with Store(db) as store:
        assert store.schema_version == SCHEMA_VERSION
        assert len(store.posts()) == 1


def test_migrates_version_1(tmp_path: Path) -> None:
    """A database written by schema version 1 (before error notifications) keeps its rows."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db, autocommit=True)
    conn.executescript(f"BEGIN; {_MIGRATIONS[0]}; PRAGMA user_version = 1; COMMIT;")
    conn.execute(
        "INSERT INTO posts (sha256, file_name, source, iso_year, iso_week, started_at)"
        " VALUES (?, 'a.pdf', 'check', 2026, 51, ?)",
        (SHA, T0.isoformat()),
    )
    conn.close()
    with Store(db) as store:
        assert store.schema_version == SCHEMA_VERSION == 8
        assert [post.file_name for post in store.posts()] == ["a.pdf"]
        assert store.error_notifications() == []


def test_migrates_version_2_keeps_weekly_checks(tmp_path: Path) -> None:
    """A database of schema version 2 gets `missed_reported_at`; its weekly checks stay."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db, autocommit=True)
    conn.executescript(
        f"BEGIN; {_MIGRATIONS[0]}; {_MIGRATIONS[1]}; PRAGMA user_version = 2; COMMIT;"
    )
    conn.execute(
        "INSERT INTO weekly_checks (iso_year, iso_week, completed_at, posted)"
        " VALUES (2026, 51, ?, 1)",
        (T0.isoformat(),),
    )
    conn.close()
    with Store(db) as store:
        assert store.schema_version == SCHEMA_VERSION
        check = store.weekly_check(WEEK)
        assert check is not None
        assert (check.completed_at, check.posted, check.missed_reported_at) == (T0, 1, None)
        store.record_missed_reported(WEEK, T0)
        check = store.weekly_check(WEEK)
        assert check is not None
        assert check.missed_reported_at == T0
        assert check.completed_at == T0  # other columns untouched


def test_newer_schema_refused(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(StoreError, match="newer than supported"):
        Store(db)
    with pytest.raises(StoreError, match="newer than supported"):
        Store.snapshot(db)


def test_unopenable_path(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="state database"):
        Store(tmp_path / "missing" / "state.db")


def test_snapshot_leaves_file_alone(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    with Store.snapshot(db) as store:
        store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
    assert not db.exists()
    with Store(db) as store:
        post = store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
        store.complete_post(post.id, T0)
    before = db.read_bytes()
    with Store.snapshot(db) as store:
        completed = store.completed_post(SHA)
        assert completed is not None
        assert completed.id == post.id
        store.start_post(
            sha256="b" * 64, file_name="b.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
    assert db.read_bytes() == before


def test_seen_file_identity() -> None:
    with Store(":memory:") as store:
        assert store.seen_file(remote()) is None
        seen = store.record_seen(remote(), SHA, SeenOutcome.POSTED, T0)
        assert seen.first_seen_at == T0
        assert seen.outcome is SeenOutcome.POSTED
        assert store.seen_file(remote()) == seen
        # Replaced in place: other size or modification time is a different entry.
        assert store.seen_file(remote(size=4)) is None
        assert store.seen_file(remote(mod_time=T0 + timedelta(seconds=1))) is None
        assert store.seen_file(remote(path="b.pdf")) is None


def test_seen_again_keeps_first_seen() -> None:
    with Store(":memory:") as store:
        store.record_seen(remote(), SHA, SeenOutcome.SKIPPED, T0)
        post = store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
        again = store.record_seen(
            remote(), SHA, SeenOutcome.POSTED, T0 + timedelta(days=1), post.id
        )
        assert again.first_seen_at == T0
        assert again.outcome is SeenOutcome.POSTED
        assert again.post_id == post.id


def test_post_lifecycle() -> None:
    with Store(":memory:") as store:
        post = store.start_post(
            sha256=SHA,
            file_name="a.pdf",
            source=PostSource.INGEST,
            week=WEEK,
            started_at=T0,
            forced=True,
        )
        assert post.source is PostSource.INGEST
        assert post.forced
        assert not post.completed
        assert store.incomplete_post(SHA) == post
        assert store.completed_post(SHA) is None
        store.record_step(post.id, "album:1", [1, 2, 3], T0)
        store.record_step(post.id, "document", [4], T0 + timedelta(seconds=1))
        steps = store.sent_steps(post.id)
        assert list(steps) == ["album:1", "document"]
        assert steps["album:1"].message_ids == (1, 2, 3)
        done = store.complete_post(post.id, T0 + timedelta(minutes=1))
        assert done.completed_at == T0 + timedelta(minutes=1)
        assert store.incomplete_post(SHA) is None
        assert store.completed_post(SHA) == done
        # Completing again keeps the first time.
        assert store.complete_post(post.id, T0 + timedelta(days=1)) == done


def test_step_recorded_once() -> None:
    with Store(":memory:") as store:
        post = store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
        store.record_step(post.id, "photo", [1], T0)
        with pytest.raises(sqlite3.IntegrityError):
            store.record_step(post.id, "photo", [2], T0)


def test_several_posts_in_one_week() -> None:
    with Store(":memory:") as store:
        for n in range(3):
            post = store.start_post(
                sha256=f"{n}" * 64,
                file_name=f"{n}.pdf",
                source=PostSource.CHECK,
                week=WEEK,
                started_at=T0 + timedelta(hours=n),
            )
            store.complete_post(post.id, T0 + timedelta(hours=n))
        assert [p.week for p in store.posts()] == [WEEK] * 3


def test_completed_post_in_week() -> None:
    with Store(":memory:") as store:
        assert not store.has_completed_post_in_week(WEEK)
        post = store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.INGEST, week=WEEK, started_at=T0
        )
        assert not store.has_completed_post_in_week(WEEK)
        store.complete_post(post.id, T0)
        assert store.has_completed_post_in_week(WEEK)
        assert not store.has_completed_post_in_week(IsoWeek(2026, 52))
        assert not store.has_completed_post_in_week(IsoWeek(2025, 51))


def test_weekly_check() -> None:
    with Store(":memory:") as store:
        assert store.weekly_check(WEEK) is None
        assert not store.check_completed(WEEK)
        assert store.last_check_attempt(WEEK) is None
        store.record_check_attempt(WEEK, T0)
        store.record_check_attempt(WEEK, T0 + timedelta(minutes=30))
        assert store.last_check_attempt(WEEK) == T0 + timedelta(minutes=30)
        assert not store.check_completed(WEEK)
        store.record_check_completed(WEEK, T0 + timedelta(minutes=31), posted=0)
        assert store.check_completed(WEEK)
        assert not store.nothing_new_notice_sent(WEEK)
        store.record_nothing_new_notice(WEEK, T0 + timedelta(minutes=32), message_id=77)
        assert store.nothing_new_notice_sent(WEEK)
        check = store.weekly_check(WEEK)
        assert check is not None
        assert check.posted == 0
        assert check.notice_message_id == 77
        assert check.last_attempt_at == T0 + timedelta(minutes=30)
        assert not store.check_completed(IsoWeek(2026, 52))


def test_check_completed_without_attempt() -> None:
    with Store(":memory:") as store:
        store.record_check_completed(WEEK, T0, posted=2)
        check = store.weekly_check(WEEK)
        assert check is not None
        assert check.last_attempt_at == T0
        assert check.posted == 2


def test_timestamps_stored_in_utc() -> None:
    berlin = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    with Store(":memory:") as store:
        post = store.start_post(
            sha256=SHA, file_name="a.pdf", source=PostSource.CHECK, week=WEEK, started_at=berlin
        )
        assert post.started_at.utcoffset() == timedelta(0)
        assert post.started_at == berlin


def test_error_notifications() -> None:
    with Store(":memory:") as store:
        assert not store.error_notified(WEEK, "fetch", "boom")
        first = store.record_error_notification(WEEK, "fetch", "boom", T0, 7)
        assert (first.week, first.step, first.error, first.message_id) == (WEEK, "fetch", "boom", 7)
        assert first.reply_to is None
        assert first.resolved_at is None
        assert store.error_notified(WEEK, "fetch", "boom")
        assert not store.error_notified(WEEK, "render", "boom")
        assert not store.error_notified(WEEK, "fetch", "other")
        assert not store.error_notified(IsoWeek(2026, 52), "fetch", "boom")
        reply = store.record_error_notification(WEEK, "send", "x", T0, 8, reply_to=3)
        assert reply.reply_to == 3
        later = T0 + timedelta(hours=1)
        assert store.resolve_error_notifications(later) == 2
        assert store.resolve_error_notifications(later) == 0
        assert not store.error_notified(WEEK, "fetch", "boom")
        assert [n.resolved_at for n in store.error_notifications()] == [later, later]
        store.record_error_notification(WEEK, "fetch", "boom", later, 9)
        assert store.error_notified(WEEK, "fetch", "boom")
        assert [n.message_id for n in store.error_notifications()] == [7, 8, 9]


def test_uploads() -> None:
    with Store(":memory:") as store:
        assert store.last_upload(SHA) is None
        first = store.record_upload(SHA, "2026-KW51_Plan.pdf", T0)
        assert (first.sha256, first.path, first.uploaded_at) == (SHA, "2026-KW51_Plan.pdf", T0)
        later = T0 + timedelta(hours=1)
        store.record_upload(SHA, "2026-KW51_Plan_2.pdf", later)
        last = store.last_upload(SHA)
        assert last is not None
        assert (last.path, last.uploaded_at) == ("2026-KW51_Plan_2.pdf", later)
        assert store.last_upload("0" * 64) is None


def test_telegram_updates() -> None:
    with Store(":memory:") as store:
        assert store.last_update_id() is None
        store.record_update(7, "message", T0)
        store.record_update(9, "message", T0)
        store.record_update(7, "message", T0 + timedelta(hours=1))  # again: no change
        assert store.last_update_id() == 9
        rows = store._conn.execute("SELECT update_id, handled_at FROM telegram_updates").fetchall()
        assert rows == [(7, T0.isoformat()), (9, T0.isoformat())]


def test_migrates_version_7_keeps_pending_notes(tmp_path: Path) -> None:
    """A database of schema version 7 gets `pending_notes.reminder_message_id`; its pending
    notes stay, and an old reminder has no message id."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db, autocommit=True)
    conn.executescript(f"BEGIN; {'; '.join(_MIGRATIONS[:7])}; PRAGMA user_version = 7; COMMIT;")
    conn.execute(
        "INSERT INTO pending_notes (sha256, remote_path, local_path, created_at,"
        " question_message_id, asked_at, reminded_at) VALUES (?, 'a.pdf', '/w/a.pdf', ?, 5, ?, ?)",
        (SHA, T0.isoformat(), T0.isoformat(), T0.isoformat()),
    )
    conn.close()
    with Store(db) as store:
        assert store.schema_version == SCHEMA_VERSION == 8
        (note,) = store.open_pending_notes()
        assert (note.question_message_id, note.reminded_at, note.reminder_message_id) == (
            5,
            T0,
            None,
        )
        assert store.file_of_message(5) == SHA
        store.record_reminder(note.id, T0, 6)
        assert store.file_of_message(6) == SHA


def test_file_of_message() -> None:
    other = "b" * 64
    with Store(":memory:") as store:
        note = store.create_pending_note(SHA, "a.pdf", "/w/a.pdf", T0)
        store.record_question(note.id, 10, 2, T0)
        store.record_reminder(note.id, T0, 11)
        post = store.start_post(
            sha256=other, file_name="b.pdf", source=PostSource.CHECK, week=WEEK, started_at=T0
        )
        store.record_step(post.id, "album:1", [20, 21, 22], T0)
        store.record_step(post.id, "notice:pdf_too_large", [23], T0)
        assert [store.file_of_message(i) for i in (10, 11, 20, 21, 22, 23)] == [
            SHA,
            SHA,
            other,
            other,
            other,
            other,
        ]
        for unknown in (2, 12, 24, 220):
            assert store.file_of_message(unknown) is None
        by_message = store.post_by_message(21)
        assert by_message is not None
        assert by_message.id == post.id


def test_remote_paths_newest_first_without_repeats() -> None:
    with Store(":memory:") as store:
        assert store.remote_paths(SHA) == []
        store.record_seen(remote("old.pdf"), SHA, SeenOutcome.POSTED, T0)
        store.record_upload(SHA, "2026-KW51_a.pdf", T0 + timedelta(hours=1))
        store.create_pending_note(SHA, "old.pdf", "/w/old.pdf", T0 + timedelta(hours=2))
        store.create_pending_note(SHA, None, "/w/x.pdf", T0 + timedelta(hours=3))
        store.record_seen(remote("other.pdf"), "c" * 64, SeenOutcome.POSTED, T0)
        assert store.remote_paths(SHA) == ["old.pdf", "2026-KW51_a.pdf"]
