"""Ingesting a local PDF: the target name, the upload and the post (fakes only)."""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.cli import main
from kita_service.clock import FixedClock
from kita_service.config import Config, parse_config
from kita_service.errors import FailedStep, StepFailed
from kita_service.ingest import free_name, ingest, run_ingest, target_name
from kita_service.notify import Notifier
from kita_service.pipeline import Pipeline
from kita_service.source import RemoteFile, SourceError
from kita_service.store import PostSource, SeenOutcome, Store
from kita_service.telegram import FakeTelegramClient, TelegramError
from kita_service.templates import TemplateRenderError

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 18, 0, tzinfo=BERLIN)  # Monday, ISO week 51
TELEGRAM_ENV = {"TELEGRAM_BOT_TOKEN": "123456:SECRET-token_value", "TELEGRAM_CHAT_ID": "42"}
EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()
PDF = b"%PDF-1.4 Wochenplan"


@pytest.fixture(autouse=True)
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(EXAMPLE)
    (tmp_path / "Wochenplan.pdf").write_bytes(PDF)
    return tmp_path


def env(workdir: Path) -> dict[str, str]:
    return {
        "KITA_RCLONE_REMOTE": "pcloud:",
        "KITA_RCLONE_PATH": "Kita",
        "KITA_WORK_DIR": str(workdir / "work"),
        "KITA_DB": str(workdir / "state.db"),
        **TELEGRAM_ENV,
    }


def run(
    workdir: Path,
    source: FakeSource,
    telegram: FakeTelegramClient | None,
    *args: str,
    command: str = "ingest",
    clock: FixedClock | None = None,
) -> int:
    clock = clock or FixedClock(NOW)
    if command == "ingest" and "--pdf" not in args:
        args = ("--pdf", "Wochenplan.pdf", *args)
    return main([command, *args], env(workdir), FakeRenderer(2), source, clock, telegram)


def name(source: str = "", file_name: str = "Wochenplan.pdf", now: datetime = NOW, **kw) -> str:
    config = parse_config({"ingest": {"name": source}} if source else {})
    taken: set[str] = kw.get("taken", set())
    return target_name(config.ingest.name, file_name, now, BERLIN, lambda n: n in taken)


def sent_files(telegram: FakeTelegramClient) -> list[str]:
    return [call.files[-1].name for call in telegram.calls if call.files]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- the target name -------------------------------------------------------------------------


def test_default_name() -> None:
    assert name() == "2026-KW51_Wochenplan.pdf"
    assert name(file_name="Plan KW 51.PDF") == "2026-KW51_Plan KW 51.pdf"
    assert name(file_name="scan") == "2026-KW51_scan.pdf"


def test_custom_name() -> None:
    template = "{{ year }}-{{ month }}-{{ day }} {{ original_name | upper }}{{ ext }}"
    assert name(template) == "2026-12-14 WOCHENPLAN.pdf"


def test_name_iso_week_at_year_boundary() -> None:
    # Fri 1 Jan 2027 is in ISO week 53 of 2026; Mon 4 Jan 2027 in week 01 of 2027.
    assert name(now=datetime(2027, 1, 1, 12, tzinfo=BERLIN)) == "2026-KW53_Wochenplan.pdf"
    assert name(now=datetime(2027, 1, 4, 12, tzinfo=BERLIN)) == "2027-KW01_Wochenplan.pdf"


def test_name_just_after_midnight_in_berlin() -> None:
    # 23:30 UTC on Sunday 13 Dec is 00:30 on Monday 14 Dec in Berlin: already week 51.
    assert name(now=datetime(2026, 12, 13, 23, 30, tzinfo=UTC)) == "2026-KW51_Wochenplan.pdf"
    assert name(now=datetime(2026, 12, 13, 22, 59, tzinfo=UTC)) == "2026-KW50_Wochenplan.pdf"


def test_name_clash_adds_counter() -> None:
    taken = {"2026-KW51_Wochenplan.pdf"}
    assert name(taken=taken) == "2026-KW51_Wochenplan_2.pdf"
    taken.add("2026-KW51_Wochenplan_2.pdf")
    assert name(taken=taken) == "2026-KW51_Wochenplan_3.pdf"
    assert name("{{ original_name }}", taken={"Wochenplan"}) == "Wochenplan_2"


def test_free_name_keeps_the_folder() -> None:
    taken = {"a.pdf", "a_2.pdf", "sub/b.pdf"}
    assert free_name("a.pdf", taken.__contains__) == "a_3.pdf"
    assert free_name("sub/b.pdf", taken.__contains__) == "sub/b_2.pdf"
    assert free_name("c.pdf", taken.__contains__) == "c.pdf"


def test_name_must_be_plain_file_name_at_run_time() -> None:
    config = parse_config({"ingest": {"name": "{{ original_name }}"}})
    with pytest.raises(TemplateRenderError, match=r"ingest.name: '\.\.' is not a plain file"):
        target_name(config.ingest.name, "..", NOW, BERLIN, lambda _: False)


@pytest.mark.parametrize(
    ("template", "match"),
    [
        ("{{ original_nme }}.pdf", "unknown template variable.*original_nme"),
        ("{{ file_name }}.pdf", "unknown template variable.*file_name"),
        ("{{ iso_week ", "ingest.name: template syntax error"),
        ("{{ iso_year }}/{{ original_name }}.pdf", "not a plain file name"),
        ("", "not a plain file name"),
    ],
)
def test_bad_name_is_config_error(
    workdir: Path, template: str, match: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text(f"[ingest]\nname = {template!r}\n")
    assert main(["check-config"], {}) == 2
    assert main(["ingest", "--pdf", "Wochenplan.pdf"], env(workdir)) == 2
    assert re.search(match, capsys.readouterr().err)


def test_check_config_shows_ingest_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}, None, None, FixedClock(NOW)) == 0
    out = capsys.readouterr().out
    assert (
        "Ingest: Wochenplan.pdf is stored as '2026-KW51_Wochenplan.pdf' in the base folder "
        "(a counter is added on a name clash)"
    ) in out
    assert "Warning" not in out


def test_check_config_warns_if_pattern_misses_ingested_files(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text('[source]\npattern = "Plan*.pdf"\n')
    assert main(["check-config"], {}, None, None, FixedClock(NOW)) == 0
    assert (
        "Warning: the example ingest.name '2026-KW51_Wochenplan.pdf' does not match "
        "source.pattern 'Plan*.pdf': the folder check does not see ingested files"
    ) in capsys.readouterr().out


# --- kita-service ingest ---------------------------------------------------------------------


def test_ingest_uploads_and_posts_once(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource(upload_time=NOW)
    telegram = FakeTelegramClient()
    assert run(workdir, source, telegram) == 0
    (uploaded,) = source.uploaded
    assert uploaded.path == "2026-KW51_Wochenplan.pdf"
    assert source.files[uploaded] == PDF
    assert sent_files(telegram) == ["page-2.jpg", "Wochenplan.pdf"]
    assert telegram.calls[0].caption == "KW 51/2026"
    out = capsys.readouterr().out
    assert "Uploaded Wochenplan.pdf as 2026-KW51_Wochenplan.pdf" in out
    assert "Sent Wochenplan.pdf: 3 message(s)" in out
    with Store(workdir / "state.db") as s:
        (post,) = s.posts()
        assert (post.sha256, post.source, post.forced) == (sha(PDF), PostSource.INGEST, False)
        assert post.completed
        upload = s.last_upload(sha(PDF))
        assert upload is not None
        assert upload.path == "2026-KW51_Wochenplan.pdf"
    # Again: nothing uploaded, nothing sent.
    assert run(workdir, source, telegram) == 0
    assert len(source.uploaded) == 1
    assert len(telegram.calls) == 2
    assert (
        "Wochenplan.pdf: skipped, already sent on 2026-12-14 18:00 CET" in capsys.readouterr().out
    )
    with Store(workdir / "state.db") as s:
        assert len(s.posts()) == 1


def test_ingest_note(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    assert run(workdir, FakeSource(), telegram, "--note", "Sommerfest") == 0
    assert telegram.calls[0].caption == "KW 51/2026 Sommerfest"


def test_ingest_name_clash(workdir: Path) -> None:
    source = FakeSource()
    existing = source.add("2026-KW51_Wochenplan.pdf", NOW - timedelta(days=1), b"%PDF other")
    second = source.add("2026-KW51_Wochenplan_2.pdf", NOW - timedelta(days=1), b"%PDF other 2")
    assert run(workdir, source, FakeTelegramClient()) == 0
    assert [f.path for f in source.uploaded] == ["2026-KW51_Wochenplan_3.pdf"]
    assert source.files[existing] == b"%PDF other"
    assert source.files[second] == b"%PDF other 2"


def test_ingest_force_uploads_a_second_copy(workdir: Path) -> None:
    source = FakeSource()
    telegram = FakeTelegramClient()
    assert run(workdir, source, telegram) == 0
    assert run(workdir, source, telegram, "--force") == 0
    assert [f.path for f in source.uploaded] == [
        "2026-KW51_Wochenplan.pdf",
        "2026-KW51_Wochenplan_2.pdf",
    ]
    assert len(telegram.calls) == 4
    with Store(workdir / "state.db") as s:
        assert [(p.source, p.forced) for p in s.posts()] == [
            (PostSource.INGEST, False),
            (PostSource.INGEST, True),
        ]


def test_ingest_then_check_round_trip(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource(upload_time=NOW)
    telegram = FakeTelegramClient()
    assert run(workdir, source, telegram) == 0
    # Another file dropped into the folder by hand in the same week.
    other = source.add("Speiseplan.pdf", NOW + timedelta(hours=1), b"%PDF Speiseplan")
    later = FixedClock(NOW + timedelta(hours=2))
    capsys.readouterr()
    assert run(workdir, source, telegram, command="once", clock=later) == 0
    out = capsys.readouterr().out
    assert "2026-KW51_Wochenplan.pdf: skipped, already sent on 2026-12-14 18:00 CET" in out
    assert sent_files(telegram) == ["page-2.jpg", "Wochenplan.pdf", "page-2.jpg", "Speiseplan.pdf"]
    (uploaded,) = source.uploaded
    with Store(workdir / "state.db") as s:
        ingested, checked = s.posts()
        assert (ingested.source, checked.source) == (PostSource.INGEST, PostSource.CHECK)
        seen = s.seen_file(uploaded)
        assert seen is not None
        assert (seen.outcome, seen.post_id) == (SeenOutcome.SKIPPED, ingested.id)
        seen_other = s.seen_file(other)
        assert seen_other is not None
        assert seen_other.outcome is SeenOutcome.POSTED
    # The next check fetches neither again.
    assert run(workdir, source, telegram, command="once", clock=later) == 0
    assert len(telegram.calls) == 4
    assert len(source.copied) == 2


def test_ingest_dry_run(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("2026-KW51_Wochenplan.pdf", NOW - timedelta(days=1), b"%PDF other")
    assert (
        main(
            ["ingest", "--pdf", "Wochenplan.pdf", "--dry-run", "--note", "Sommerfest"],
            {"KITA_RCLONE_REMOTE": "pcloud:", "KITA_DB": str(workdir / "state.db")},
            FakeRenderer(2),
            source,
            FixedClock(NOW),
            None,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Dry run: would upload Wochenplan.pdf as 2026-KW51_Wochenplan_2.pdf" in out
    assert "Dry run: Wochenplan.pdf: would post" in out
    assert source.uploaded == []
    assert not (workdir / "state.db").exists()
    assert (workdir / "out" / "message.txt").read_text() == "KW 51/2026 Sommerfest\n"
    assert (workdir / "out" / "plan.txt").exists()


def test_ingest_dry_run_after_send(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    assert run(workdir, source, FakeTelegramClient()) == 0
    capsys.readouterr()
    assert run(workdir, source, None, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Dry run: Wochenplan.pdf: would skip, already sent on 2026-12-14 18:00 CET" in out
    assert len(source.uploaded) == 1


def test_ingest_needs_remote_and_telegram(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_remote = {k: v for k, v in env(workdir).items() if k != "KITA_RCLONE_REMOTE"}
    assert main(["ingest", "--pdf", "Wochenplan.pdf"], no_remote, FakeRenderer()) == 2
    assert "KITA_RCLONE_REMOTE is not set" in capsys.readouterr().err
    no_bot = {k: v for k, v in env(workdir).items() if not k.startswith("TELEGRAM")}
    source = FakeSource()
    assert main(["ingest", "--pdf", "Wochenplan.pdf"], no_bot, FakeRenderer(), source) == 2
    assert source.uploaded == []


def test_ingest_missing_pdf(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(workdir, FakeSource(), FakeTelegramClient(), "--pdf", "nope.pdf") == 2
    assert "PDF not found: nope.pdf" in capsys.readouterr().err


def test_ingest_requires_pdf(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        main(["ingest"], {})
    assert e.value.code == 2


class UploadFails(FakeSource):
    def upload(self, local: Path, remote_path: str) -> RemoteFile:
        raise SourceError("upload: rclone failed with exit code 1: network down")


def test_upload_failure_is_reported(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    assert run(workdir, UploadFails(), telegram) == 1
    assert "kita-service: upload failed: upload: rclone failed" in capsys.readouterr().err
    (call,) = telegram.calls
    assert call.text == (
        "⚠️ kita-service: upload failed — upload: rclone failed with exit code 1: network down"
    )
    with Store(workdir / "state.db") as s:
        assert s.posts() == []
        assert s.last_upload(sha(PDF)) is None


def test_retry_after_failed_send_does_not_upload_again(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = FakeSource()
    telegram = FakeTelegramClient()
    telegram.fail_on = "sendDocument"
    telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    assert run(workdir, source, telegram) == 1
    assert "send failed" in capsys.readouterr().err
    assert run(workdir, source, telegram) == 0
    assert "Wochenplan.pdf: using the upload of 2026-12-14 18:00 CET, 2026-KW51_Wochenplan.pdf" in (
        capsys.readouterr().out
    )
    assert len(source.uploaded) == 1
    # The album went out once; the retry sent the document only (and the error message before).
    assert [c.method for c in telegram.calls] == ["sendMediaGroup", "sendMessage", "sendDocument"]
    with Store(workdir / "state.db") as s:
        (post,) = s.posts()
        assert post.completed
        assert post.source is PostSource.INGEST


def failed_send(workdir: Path, source: FakeSource) -> FakeTelegramClient:
    """Ingest with a failing sendDocument: the PDF is uploaded, the post stops halfway."""
    telegram = FakeTelegramClient()
    telegram.fail_on = "sendDocument"
    telegram.error = TelegramError("sendDocument", "Bad Gateway", 502)
    assert run(workdir, source, telegram) == 1
    return telegram


def remove(source: FakeSource, path: str) -> None:
    (gone,) = [f for f in source.files if f.path == path]
    del source.files[gone]


def test_retry_uploads_again_if_the_upload_was_deleted(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = FakeSource()
    telegram = failed_send(workdir, source)
    remove(source, "2026-KW51_Wochenplan.pdf")
    capsys.readouterr()
    later = FixedClock(NOW + timedelta(hours=1))
    assert run(workdir, source, telegram, clock=later) == 0
    out = capsys.readouterr().out
    assert (
        "Wochenplan.pdf: the upload of 2026-12-14 18:00 CET, 2026-KW51_Wochenplan.pdf, is missing"
        in out
    )
    assert "Uploaded Wochenplan.pdf again as 2026-KW51_Wochenplan.pdf" in out
    assert [f.path for f in source.uploaded] == ["2026-KW51_Wochenplan.pdf"] * 2
    assert source.files[source.uploaded[-1]] == PDF
    assert [c.method for c in telegram.calls] == ["sendMediaGroup", "sendMessage", "sendDocument"]
    with Store(workdir / "state.db") as s:
        upload = s.last_upload(sha(PDF))
        assert upload is not None
        assert upload.path == "2026-KW51_Wochenplan.pdf"
        assert upload.uploaded_at == (NOW + timedelta(hours=1)).astimezone(UTC)
        (post,) = s.posts()
        assert post.completed


def test_retry_uploads_with_counter_if_another_file_took_the_name(workdir: Path) -> None:
    source = FakeSource()
    telegram = failed_send(workdir, source)
    remove(source, "2026-KW51_Wochenplan.pdf")
    source.add("2026-KW51_Wochenplan.pdf", NOW, b"%PDF-1.4 another, longer file")
    assert run(workdir, source, telegram) == 0
    assert [f.path for f in source.uploaded] == [
        "2026-KW51_Wochenplan.pdf",
        "2026-KW51_Wochenplan_2.pdf",
    ]
    with Store(workdir / "state.db") as s:
        upload = s.last_upload(sha(PDF))
        assert upload is not None
        assert upload.path == "2026-KW51_Wochenplan_2.pdf"
        (post,) = s.posts()
        assert post.completed


def test_retry_uploads_with_counter_if_a_folder_took_the_name(workdir: Path) -> None:
    source = FakeSource()
    telegram = failed_send(workdir, source)
    remove(source, "2026-KW51_Wochenplan.pdf")
    source.add("2026-KW51_Wochenplan.pdf/inside.pdf", NOW)
    assert run(workdir, source, telegram) == 0
    assert source.uploaded[-1].path == "2026-KW51_Wochenplan_2.pdf"


def test_retry_dry_run_would_upload_again(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = FakeSource()
    failed_send(workdir, source)
    remove(source, "2026-KW51_Wochenplan.pdf")
    capsys.readouterr()
    assert run(workdir, source, None, "--dry-run", "--out", str(workdir / "plan")) == 0
    out = capsys.readouterr().out
    assert "Dry run: would upload Wochenplan.pdf again as 2026-KW51_Wochenplan.pdf" in out
    assert len(source.uploaded) == 1
    with Store(workdir / "state.db") as s:
        upload = s.last_upload(sha(PDF))
        assert upload is not None
        assert upload.uploaded_at == NOW.astimezone(UTC)


class ExistsFails(FakeSource):
    def exists(self, remote_path: str) -> bool:
        if self.uploaded:
            raise SourceError("upload: rclone failed with exit code 1: network down")
        return super().exists(remote_path)


def test_failing_existence_check_is_an_upload_failure(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = ExistsFails()
    telegram = failed_send(workdir, source)
    capsys.readouterr()
    assert run(workdir, source, telegram) == 1
    assert "kita-service: upload failed: upload: rclone failed" in capsys.readouterr().err
    assert len(source.uploaded) == 1


# --- run_ingest, the entry point of the /ingest command ---------------------------------------


def pipeline(workdir: Path, store: Store, telegram: FakeTelegramClient) -> Pipeline:
    return Pipeline(Config(), store, FakeRenderer(1), FixedClock(NOW), telegram, "42")


def test_run_ingest_answers_failure(workdir: Path) -> None:
    telegram = FakeTelegramClient(first_id=100)
    with Store(workdir / "state.db") as s:
        p = pipeline(workdir, s, telegram)
        notifier = Notifier(Config(), s, FixedClock(NOW), telegram, "42")
        for _ in range(2):  # an answer is sent every time, also for an open error
            with pytest.raises(StepFailed) as e:
                run_ingest(
                    p,
                    notifier,
                    UploadFails(),
                    workdir / "Wochenplan.pdf",
                    workdir / "out",
                    reply_to=7,
                )
            assert e.value.step is FailedStep.UPLOAD
        assert [(c.method, c.reply_to) for c in telegram.calls] == [("sendMessage", 7)] * 2
        result = run_ingest(
            p, notifier, FakeSource(), workdir / "Wochenplan.pdf", workdir / "out", note="X"
        )
        assert result.target == "2026-KW51_Wochenplan.pdf"
        assert result.uploaded
        assert not result.already_sent
        assert telegram.calls[2].caption == "KW 51/2026 X"
        assert all(n.resolved_at is not None for n in s.error_notifications())


def test_ingest_already_sent_result(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    with Store(workdir / "state.db") as s:
        p = pipeline(workdir, s, telegram)
        pdf = workdir / "Wochenplan.pdf"
        first = ingest(p, FakeSource(), pdf, workdir / "out")
        again = ingest(p, FakeSource(), pdf, workdir / "out")
        assert again.already_sent
        assert again.target is None
        assert not again.uploaded
        assert again.post.post == first.post.post
