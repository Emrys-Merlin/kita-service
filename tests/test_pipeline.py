"""The folder check and the post of one file, with the state database (fakes only)."""

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.cli import main
from kita_service.clock import FixedClock, IsoWeek
from kita_service.config import parse_config
from kita_service.errors import FailedStep, StepFailed
from kita_service.pipeline import FoundFile, Pipeline, check, find_new_files, post_file
from kita_service.source import RemoteFile
from kita_service.store import PostSource, SeenOutcome, Store
from kita_service.telegram import FakeTelegramClient, TelegramError
from kita_service.telegram.client import Button

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
CLOCK = FixedClock(NOW)
TELEGRAM_ENV = {"TELEGRAM_BOT_TOKEN": "123456:SECRET-token_value", "TELEGRAM_CHAT_ID": "42"}
EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()


@pytest.fixture(autouse=True)
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(EXAMPLE)
    return tmp_path


def env(workdir: Path) -> dict[str, str]:
    return {
        "KITA_RCLONE_REMOTE": "pcloud:",
        "KITA_WORK_DIR": str(workdir / "work"),
        "KITA_DB": str(workdir / "state.db"),
        **TELEGRAM_ENV,
    }


def once(
    workdir: Path,
    source: FakeSource,
    telegram: FakeTelegramClient,
    *args: str,
    pages: int = 2,
    clock: FixedClock = CLOCK,
) -> int:
    return main(["once", *args], env(workdir), FakeRenderer(pages), source, clock, telegram)


def store(workdir: Path) -> Store:
    return Store(workdir / "state.db")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sent_files(telegram: FakeTelegramClient) -> list[str]:
    """The last file of each call that sent files: the last page of an album, or the PDF."""
    return [call.files[-1].name for call in telegram.calls if call.files]


def error_messages(telegram: FakeTelegramClient) -> list[str]:
    return [call.text or "" for call in telegram.calls if call.method == "sendMessage"]


class FailNth(FakeTelegramClient):
    """Fails the `n`-th call (1-based, counting every send method) once."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.n = n
        self.count = 0

    def send_media_group(
        self, chat_id: str, photos: Sequence[Path], caption: str | None = None
    ) -> list[int]:
        self._maybe_fail("sendMediaGroup")
        return super().send_media_group(chat_id, photos, caption)

    def send_document(self, chat_id: str, document: Path, caption: str | None = None) -> int:
        self._maybe_fail("sendDocument")
        return super().send_document(chat_id, document, caption)

    def send_photo(
        self,
        chat_id: str,
        photo: Path,
        caption: str | None = None,
        buttons: Sequence[Button] = (),
    ) -> int:
        self._maybe_fail("sendPhoto")
        return super().send_photo(chat_id, photo, caption, buttons)

    def _maybe_fail(self, method: str) -> None:
        self.count += 1
        if self.count == self.n:
            raise TelegramError(method, "Bad Gateway", 502)


def test_new_file_posted_once(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    a = source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert sent_files(telegram) == ["page-2.jpg", "a.pdf"]
    assert source.copied == [a]
    capsys.readouterr()
    assert once(workdir, source, telegram) == 0
    assert len(telegram.calls) == 2
    assert source.copied == [a]  # not fetched again
    out = capsys.readouterr().out
    assert "a.pdf: skipped, seen on 2026-12-14 18:00 CET" in out
    assert "nothing new" in out
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.sha256 == sha(b"%PDF a")
        assert post.file_name == "a.pdf"
        assert post.source is PostSource.CHECK
        assert post.week == IsoWeek(2026, 51)
        assert post.completed_at == NOW
        assert not post.forced
        assert list(s.sent_steps(post.id)) == ["album:1", "document"]
        assert s.sent_steps(post.id)["album:1"].message_ids == (1, 2)
        seen = s.seen_file(a)
        assert seen is not None
        assert seen.outcome is SeenOutcome.POSTED
        assert seen.post_id == post.id


def test_two_files_failure_on_second(workdir: Path) -> None:
    source = FakeSource()
    source.add("b.pdf", NOW - timedelta(hours=1), b"%PDF b")
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FailNth(3)  # a: album, document; b: album fails
    assert once(workdir, source, telegram) == 1
    assert sent_files(telegram) == ["page-2.jpg", "a.pdf"]
    assert error_messages(telegram) == [
        "⚠️ kita-service: send failed — telegram sendMediaGroup failed 502: Bad Gateway"
    ]
    assert once(workdir, source, telegram) == 0
    assert sent_files(telegram) == ["page-2.jpg", "a.pdf", "page-2.jpg", "b.pdf"]
    assert telegram.calls[3].caption == "KW 51/2026"
    with store(workdir) as s:
        posts = s.posts()
        assert [(p.file_name, p.completed) for p in posts] == [("a.pdf", True), ("b.pdf", True)]
        assert [p.sha256 for p in posts] == [sha(b"%PDF a"), sha(b"%PDF b")]


def test_resume_after_failed_album(workdir: Path) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FailNth(2)  # 12 pages: album 1 (6), album 2 (6) fails
    assert once(workdir, source, telegram, pages=12) == 1
    assert [(c.method, c.caption) for c in telegram.calls] == [
        ("sendMediaGroup", "KW 51/2026"),
        ("sendMessage", None),
    ]
    with store(workdir) as s:
        post = s.incomplete_post(sha(b"%PDF a"))
        assert post is not None
        assert list(s.sent_steps(post.id)) == ["album:1"]
        assert s.seen_file(next(iter(source.files))) is None
    assert once(workdir, source, telegram, pages=12) == 0
    assert [(c.method, c.files[0].name, c.caption) for c in telegram.calls[2:]] == [
        ("sendMediaGroup", "page-7.jpg", None),
        ("sendDocument", "a.pdf", None),
    ]
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.completed
        assert list(s.sent_steps(post.id)) == ["album:1", "album:2", "document"]


def test_first_run_age_guard(workdir: Path) -> None:
    (workdir / "config.toml").write_text("[source]\nmax_age_days = 7\n")
    source = FakeSource()
    for years in range(1, 4):
        source.add(f"old{years}.pdf", NOW - timedelta(days=365 * years), f"old {years}".encode())
    source.add("old-week.pdf", NOW - timedelta(days=8), b"old week")
    recent = source.add("recent.pdf", NOW - timedelta(days=2), b"recent")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert sent_files(telegram) == ["page-2.jpg", "recent.pdf"]
    assert source.copied == [recent]
    with store(workdir) as s:
        assert [p.file_name for p in s.posts()] == ["recent.pdf"]
        old = [f for f in source.files if f.name != "recent.pdf"]
        assert all(s.seen_file(f) is None for f in old)


def ingest_post(workdir: Path, data: bytes) -> None:
    with store(workdir) as s:
        post = s.start_post(
            sha256=sha(data),
            file_name="2026-KW51_Plan.pdf",
            source=PostSource.INGEST,
            week=IsoWeek(2026, 51),
            started_at=NOW - timedelta(hours=2),
        )
        s.complete_post(post.id, NOW - timedelta(hours=2))


def test_ingested_file_skipped(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ingest_post(workdir, b"%PDF plan")
    source = FakeSource()
    listed = source.add("2026-KW51_Plan.pdf", NOW - timedelta(hours=1), b"%PDF plan")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert telegram.calls == []
    out = capsys.readouterr().out
    assert "2026-KW51_Plan.pdf: skipped, already sent on 2026-12-14 16:00 CET" in out
    with store(workdir) as s:
        seen = s.seen_file(listed)
        assert seen is not None
        assert seen.outcome is SeenOutcome.SKIPPED
        assert seen.post_id == s.posts()[0].id
        assert len(s.posts()) == 1
    # Seen now: the next run does not even fetch it.
    assert once(workdir, source, telegram) == 0
    assert source.copied == [listed]


def test_replaced_in_place_and_renamed(workdir: Path) -> None:
    source = FakeSource()
    first = source.add("plan.pdf", NOW - timedelta(days=2), b"%PDF v1")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert len(telegram.calls) == 2
    # Replaced in place with new content: same path, other size and time.
    del source.files[first]
    source.add("plan.pdf", NOW - timedelta(days=1), b"%PDF v2 longer")
    assert once(workdir, source, telegram) == 0
    assert len(telegram.calls) == 4
    # The same content under a new name: skipped.
    copy = source.add("copy of plan.pdf", NOW - timedelta(hours=1), b"%PDF v2 longer")
    assert once(workdir, source, telegram) == 0
    assert len(telegram.calls) == 4
    with store(workdir) as s:
        assert [p.sha256 for p in s.posts()] == [sha(b"%PDF v1"), sha(b"%PDF v2 longer")]
        seen = s.seen_file(copy)
        assert seen is not None
        assert seen.outcome is SeenOutcome.SKIPPED


def test_same_content_twice_in_one_check(workdir: Path) -> None:
    """Two new names with the same content in one check: one post, the second is skipped."""
    source = FakeSource()
    a = source.add("a.pdf", NOW - timedelta(days=2), b"%PDF same")
    b = source.add("b.pdf", NOW - timedelta(days=1), b"%PDF same")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert sent_files(telegram) == ["page-2.jpg", "a.pdf"]
    with store(workdir) as s:
        outcomes = [s.seen_file(f) for f in (a, b)]
        assert [o.outcome if o else None for o in outcomes] == [
            SeenOutcome.POSTED,
            SeenOutcome.SKIPPED,
        ]


def test_several_posts_in_one_week(workdir: Path) -> None:
    source = FakeSource()
    telegram = FakeTelegramClient()
    clock = FixedClock(NOW)
    for n in range(3):
        source.add(f"{n}.pdf", clock.now() - timedelta(minutes=1), f"%PDF {n}".encode())
        assert once(workdir, source, telegram, clock=clock) == 0
        clock.set(clock.now() + timedelta(days=1))
    assert len(telegram.calls) == 6
    with store(workdir) as s:
        posts = s.posts()
        assert [p.week for p in posts] == [IsoWeek(2026, 51)] * 3
        assert all(p.completed for p in posts)
        assert s.has_completed_post_in_week(IsoWeek(2026, 51))


def test_force_check(workdir: Path) -> None:
    source = FakeSource()
    a = source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert once(workdir, source, telegram, "--force") == 0
    assert sent_files(telegram) == ["page-2.jpg", "a.pdf"] * 2
    assert source.copied == [a, a]
    with store(workdir) as s:
        posts = s.posts()
        assert [(p.forced, p.completed) for p in posts] == [(False, True), (True, True)]
        seen = s.seen_file(a)
        assert seen is not None
        assert seen.post_id == posts[1].id
        assert seen.first_seen_at == NOW


def test_force_pdf(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "in.pdf").write_bytes(b"%PDF local")
    telegram = FakeTelegramClient()
    source = FakeSource()
    assert once(workdir, source, telegram, "--pdf", "in.pdf") == 0
    assert len(telegram.calls) == 2
    capsys.readouterr()
    assert once(workdir, source, telegram, "--pdf", "in.pdf") == 0
    assert len(telegram.calls) == 2
    assert "in.pdf: skipped, already sent on 2026-12-14 18:00 CET" in capsys.readouterr().out
    assert once(workdir, source, telegram, "--pdf", "in.pdf", "--force") == 0
    assert len(telegram.calls) == 4
    with store(workdir) as s:
        posts = s.posts()
        assert [(p.file_name, p.forced, p.source) for p in posts] == [
            ("in.pdf", False, PostSource.CHECK),
            ("in.pdf", True, PostSource.CHECK),
        ]
    assert source.copied == []


def test_pdf_posted_then_check_skips_it(workdir: Path) -> None:
    (workdir / "in.pdf").write_bytes(b"%PDF local")
    source = FakeSource()
    listed = source.add("in.pdf", NOW - timedelta(hours=1), b"%PDF local")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram, "--pdf", "in.pdf") == 0
    with store(workdir) as s:
        assert s.seen_file(listed) is None  # --pdf records no seen file
    assert once(workdir, source, telegram) == 0
    assert len(telegram.calls) == 2


def test_dry_run_creates_no_db(workdir: Path) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    assert once(workdir, source, FakeTelegramClient(), "--dry-run") == 0
    assert not (workdir / "state.db").exists()


def test_dry_run_leaves_db_unchanged(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("seen.pdf", NOW - timedelta(days=3), b"%PDF seen")
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    ingest_post(workdir, b"%PDF ingested")
    source.add("ingested.pdf", NOW - timedelta(days=2), b"%PDF ingested")
    source.add("new.pdf", NOW - timedelta(days=1), b"%PDF new")
    db = workdir / "state.db"
    before = db.read_bytes()
    capsys.readouterr()
    calls = len(telegram.calls)
    assert once(workdir, source, telegram, "--dry-run") == 0
    assert db.read_bytes() == before
    assert len(telegram.calls) == calls
    out = capsys.readouterr().out
    assert "Dry run: seen.pdf: would skip, seen on 2026-12-14 18:00 CET" in out
    assert "Dry run: ingested.pdf: would skip, already sent on 2026-12-14 16:00 CET" in out
    assert "Dry run: new.pdf: would post" in out
    assert (workdir / "out" / "new" / "plan.txt").is_file()
    assert not (workdir / "out" / "ingested").exists()
    # --force --dry-run would post every candidate again, and still writes nothing.
    assert once(workdir, source, telegram, "--dry-run", "--force") == 0
    assert db.read_bytes() == before
    out = capsys.readouterr().out
    assert "Dry run: seen.pdf: would post again" in out
    assert "Dry run: ingested.pdf: would post again" in out


def test_dry_run_reports_resume(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    assert once(workdir, source, FailNth(2)) == 1
    capsys.readouterr()
    assert once(workdir, source, FakeTelegramClient(), "--dry-run") == 0
    out = capsys.readouterr().out
    assert (
        "Dry run: a.pdf: would resume the post started on 2026-12-14 18:00 CET, "
        "1 of 2 step(s) already sent"
    ) in out


def test_nothing_on_remote_is_not_an_error(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = FakeSource()
    source.add("old.pdf", NOW - timedelta(days=30))
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 0
    assert "0 file(s) on the remote\nnothing new\n" in capsys.readouterr().out
    assert telegram.calls == []


def test_bad_db_path(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environ = {**env(workdir), "KITA_DB": str(workdir / "missing" / "state.db")}
    code = main(["once"], environ, FakeRenderer(1), FakeSource(), CLOCK, FakeTelegramClient())
    assert code == 1
    assert "state database" in capsys.readouterr().err


# The two parts of the check, called on their own (as the note question will).


def pipeline(workdir: Path, s: Store, telegram: FakeTelegramClient | None) -> Pipeline:
    config = parse_config({})
    out: list[str] = []
    return Pipeline(config, s, FakeRenderer(1), CLOCK, telegram, "42", out.append)


def test_find_then_post_with_note(workdir: Path) -> None:
    source = FakeSource()
    a = source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        p = pipeline(workdir, s, telegram)
        found = find_new_files(p, source, workdir / "work")
        assert [f.remote for f in found.new] == [a]
        assert telegram.calls == []
        assert s.seen_file(a) is None  # part 1 records only skipped files
        result = post_file(p, found.new[0], workdir / "out", note="Sommerfest")
        assert result.sent
        assert result.messages == 2
        assert [c.caption for c in telegram.calls] == ["KW 51/2026 Sommerfest", None]
        # Posting the same file again sends nothing.
        again = post_file(p, found.new[0], workdir / "out", note="Sommerfest")
        assert not again.sent
        assert again.post == result.post
        assert len(telegram.calls) == 2


def test_post_file_resumes_alone(workdir: Path) -> None:
    pdf = workdir / "x.pdf"
    pdf.write_bytes(b"%PDF x")
    file = FoundFile(pdf, sha(b"%PDF x"))
    with Store(":memory:") as s:
        failing = FailNth(2)
        p = pipeline(workdir, s, failing)
        with pytest.raises(StepFailed) as failed:
            post_file(p, file, workdir / "out", note="Fest")
        assert failed.value.step is FailedStep.SEND
        assert isinstance(failed.value.cause, TelegramError)
        assert [c.caption for c in failing.calls] == ["KW 51/2026 Fest"]
        telegram = FakeTelegramClient(first_id=100)
        p = pipeline(workdir, s, telegram)
        result = post_file(p, file, workdir / "out", note="Fest", source=PostSource.INGEST)
        assert [(c.method, c.caption) for c in telegram.calls] == [("sendDocument", None)]
        assert result.post is not None
        # The resumed post keeps its source; the ids of both runs are recorded.
        assert result.post.source is PostSource.CHECK
        steps = s.sent_steps(result.post.id)
        assert [step.message_ids for step in steps.values()] == [(1,), (100,)]


def test_check_result(workdir: Path) -> None:
    source = FakeSource()
    seen = source.add("seen.pdf", NOW - timedelta(days=3), b"%PDF seen")
    source.add("new.pdf", NOW - timedelta(days=1), b"%PDF new")
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        s.record_seen(seen, sha(b"%PDF seen"), SeenOutcome.POSTED, NOW)
        p = pipeline(workdir, s, telegram)
        result = check(p, source, workdir / "work", workdir / "out")
        assert [r.file.name for r in result.posted] == ["new.pdf"]
        assert result.skipped == []
        assert result.seen == [seen]
        again = check(p, source, workdir / "work", workdir / "out")
        assert again.posted == []
        assert [f.name for f in again.seen] == ["seen.pdf", "new.pdf"]


BIG = 60_000_000
"""Over Telegram's 50 MB document limit; written as a sparse file."""
BIG_NOTICE = (
    "big ist 60.0 MB groß – Telegram erlaubt höchstens 50.0 MB. "
    "Der Beitrag wurde ohne PDF gesendet."
)


class BigSource(FakeSource):
    """Copies every file as a sparse file of `BIG` bytes (its data, then zeros)."""

    def copy(self, remote_file: RemoteFile, dest_dir: Path) -> Path:
        local = super().copy(remote_file, dest_dir)
        with local.open("r+b") as f:
            f.truncate(BIG)
        return local


class FailNotice(FakeTelegramClient):
    """Fails the first `sendMessage` of the notice for a PDF over the limit."""

    failed = False

    def send_message(self, chat_id: str, text: str, reply_to: int | None = None) -> int:
        if text.startswith("big ist") and not self.failed:
            self.failed = True
            raise TelegramError("sendMessage", "Bad Gateway", 502)
        return super().send_message(chat_id, text, reply_to)


def big_source() -> BigSource:
    source = BigSource()
    source.add("big.pdf", NOW - timedelta(days=1), b"%PDF big")
    return source


def big_sha() -> str:
    return sha(b"%PDF big" + b"\0" * (BIG - len(b"%PDF big")))


def test_pdf_too_large_skipped(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    assert once(workdir, big_source(), telegram) == 0
    assert [(c.method, c.caption, c.text) for c in telegram.calls] == [
        ("sendMediaGroup", "KW 51/2026", None),
        ("sendMessage", None, BIG_NOTICE),
    ]
    assert "big.pdf is 60.0 MB, over the 50.0 MB limit: post without it" in capsys.readouterr().out
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.completed
        steps = s.sent_steps(post.id)
        assert list(steps) == ["album:1", "notice:pdf_too_large"]
        assert steps["notice:pdf_too_large"].message_ids == (3,)
    # Never twice: a second run sends nothing, --force sends the post and the notice again.
    assert once(workdir, big_source(), telegram) == 0
    assert len(telegram.calls) == 2
    assert once(workdir, big_source(), telegram, "--force") == 0
    assert [c.method for c in telegram.calls[2:]] == ["sendMediaGroup", "sendMessage"]


def test_pdf_too_large_empty_notice(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[notices]\npdf_too_large = ""\n')
    telegram = FakeTelegramClient()
    assert once(workdir, big_source(), telegram) == 0
    assert [c.method for c in telegram.calls] == ["sendMediaGroup"]
    assert (
        "WARNING kita_service.pipeline: big.pdf is 60.0 MB, over Telegram's 50.0 MB limit"
        in capsys.readouterr().out
    )
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.completed
        assert s.sent_steps(post.id)["notice:pdf_too_large"].message_ids == ()


def test_pdf_too_large_fail(workdir: Path) -> None:
    (workdir / "config.toml").write_text('[telegram]\npdf_too_large = "fail"\n')
    telegram = FakeTelegramClient()
    assert once(workdir, big_source(), telegram) == 1
    (error,) = error_messages(telegram)
    assert (
        "send failed — cannot send the post: big.pdf is 60.0 MB, documents may have at most 50.0 MB"
        in error
    )
    assert sent_files(telegram) == []
    with store(workdir) as s:
        assert s.posts() == []


def test_post_failed_with_old_error_completes(workdir: Path) -> None:
    """A post that failed on the oversized PDF (as before `pdf_too_large`) goes out at the next
    attempt, without the PDF and without a manual step."""
    (workdir / "config.toml").write_text('[telegram]\npdf_too_large = "fail"\n')
    source = big_source()
    telegram = FakeTelegramClient()
    assert once(workdir, source, telegram) == 1
    (workdir / "config.toml").write_text(EXAMPLE)
    assert once(workdir, source, telegram) == 0
    assert [(c.method, c.text) for c in telegram.calls[1:]] == [
        ("sendMediaGroup", None),
        ("sendMessage", BIG_NOTICE),
    ]
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.sha256 == big_sha()
        assert post.completed
        seen = s.seen_file(next(iter(source.files)))
        assert seen is not None
        assert seen.outcome is SeenOutcome.POSTED


def test_pdf_too_large_resumed(workdir: Path) -> None:
    source = big_source()
    telegram = FailNotice()
    assert once(workdir, source, telegram) == 1
    assert [c.method for c in telegram.calls] == ["sendMediaGroup", "sendMessage"]
    assert "send failed" in (telegram.calls[1].text or "")
    with store(workdir) as s:
        post = s.incomplete_post(big_sha())
        assert post is not None
        assert list(s.sent_steps(post.id)) == ["album:1"]
    assert once(workdir, source, telegram) == 0
    assert [(c.method, c.text) for c in telegram.calls[2:]] == [("sendMessage", BIG_NOTICE)]
    with store(workdir) as s:
        (post,) = s.posts()
        assert post.completed
        assert list(s.sent_steps(post.id)) == ["album:1", "notice:pdf_too_large"]


def test_pdf_too_large_dry_run(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    assert once(workdir, big_source(), telegram, "--dry-run") == 0
    assert telegram.calls == []
    assert not (workdir / "state.db").exists()
    plan = (workdir / "out" / "big" / "plan.txt").read_text()
    assert plan == (
        "album 1: pages 1-2, with caption\n"
        "document: skipped, big.pdf is 60.0 MB, over the 50.0 MB limit\n"
        "notice:\n"
        f"  {BIG_NOTICE}\n"
        "caption:\n"
        "  KW 51/2026\n"
    )
    assert "Dry run: big.pdf is 60.0 MB, over the 50.0 MB limit" in capsys.readouterr().out
