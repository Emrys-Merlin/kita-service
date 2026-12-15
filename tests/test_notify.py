"""Error messages and the "nothing new" notice (fakes only)."""

import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.cli import main
from kita_service.clock import FixedClock, IsoWeek
from kita_service.config import parse_config
from kita_service.errors import FailedStep, StepFailed, failing_step
from kita_service.notify import (
    ERROR_LIMIT,
    Notifier,
    error_text,
    notify_error,
    notify_nothing_new_if_due,
    report_failure,
    run_succeeded,
)
from kita_service.pipeline import Pipeline, check
from kita_service.render import RenderError
from kita_service.source import RemoteFiles, SourceError
from kita_service.store import PostSource, Store
from kita_service.telegram import FakeTelegramClient, TelegramError

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 18, 0, tzinfo=BERLIN)  # Monday, ISO week 51
WEEK = IsoWeek(2026, 51)
TOKEN = "123456:SECRET-token_value"
CHAT = "42"
TELEGRAM_ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT}
EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()
STAMP_ON = "[stamp]\nenabled = true\n"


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


def errors_sent(telegram: FakeTelegramClient) -> list[str]:
    return [c.text or "" for c in telegram.calls if c.method == "sendMessage"]


class ListFails(FakeSource):
    """A remote whose listing fails with `error` (a different one can be set between runs)."""

    def __init__(self, error: str) -> None:
        super().__init__()
        self.error = error

    def list(self, folder: str = "") -> RemoteFiles:
        raise SourceError(self.error)


class RenderFails(FakeRenderer):
    def __init__(self, error: str = "render: pdftoppm failed with exit code 1: broken") -> None:
        super().__init__(1)
        self.error = error

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        raise RenderError(self.error)


class MessageFails(FakeTelegramClient):
    """Every `sendMessage` fails: Telegram itself is the problem."""

    def send_message(self, chat_id: str, text: str, reply_to: int | None = None) -> int:
        raise TelegramError("sendMessage", "Bad Gateway", 502)


def remote_with_one_pdf() -> FakeSource:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    return source


# Each step's failure: one error message with the step, exit code 1, a logged traceback.


def _fetch(workdir: Path, telegram: FakeTelegramClient) -> int:
    source = ListFails("list: rclone failed with exit code 3: directory not found")
    return main(["once"], env(workdir), FakeRenderer(1), source, FixedClock(NOW), telegram)


def _render(workdir: Path, telegram: FakeTelegramClient) -> int:
    source = remote_with_one_pdf()
    return main(["once"], env(workdir), RenderFails(), source, FixedClock(NOW), telegram)


def _stamp(workdir: Path, telegram: FakeTelegramClient) -> int:
    (workdir / "config.toml").write_text(STAMP_ON)
    renderer = FakeRenderer(1, image=b"not a jpeg")
    source = remote_with_one_pdf()
    return main(["once"], env(workdir), renderer, source, FixedClock(NOW), telegram)


def _message(workdir: Path, telegram: FakeTelegramClient) -> int:
    # Fine for the example values (4 pages), a division by zero for 3 pages.
    (workdir / "config.toml").write_text('[message]\ntemplate = "{{ 1 / (pages - 3) }}"\n')
    source = remote_with_one_pdf()
    return main(["once"], env(workdir), FakeRenderer(3), source, FixedClock(NOW), telegram)


def _send(workdir: Path, telegram: FakeTelegramClient) -> int:
    telegram.fail_on = "sendDocument"
    telegram.error = TelegramError("sendDocument", "Request Entity Too Large", 413)
    source = remote_with_one_pdf()
    return main(["once"], env(workdir), FakeRenderer(1), source, FixedClock(NOW), telegram)


@pytest.mark.parametrize(
    ("run", "step", "error"),
    [
        (_fetch, "fetch", "list: rclone failed with exit code 3: directory not found"),
        (_render, "render", "render: pdftoppm failed with exit code 1: broken"),
        (_stamp, "stamp", "stamp: cannot read page image"),
        (_message, "message", "message.template: rendering failed: ZeroDivisionError"),
        (_send, "send", "telegram sendDocument failed 413: Request Entity Too Large"),
    ],
)
def test_step_failure_sends_one_error(
    workdir: Path, capsys: pytest.CaptureFixture[str], run, step: str, error: str
) -> None:
    telegram = FakeTelegramClient()
    assert run(workdir, telegram) == 1
    (text,) = errors_sent(telegram)
    assert text.startswith(f"⚠️ kita-service: {step} failed — {error}")
    assert "\n" not in text
    assert telegram.calls[-1].chat_id == CHAT
    captured = capsys.readouterr()
    assert f"ERROR kita_service.notify: {step} failed: {error}" in captured.out
    assert "Traceback (most recent call last)" in captured.out
    assert f"kita-service: {step} failed: {error}" in captured.err
    with Store(workdir / "state.db") as s:
        (record,) = s.error_notifications()
        assert (record.week, record.step, record.message_id) == (
            WEEK,
            step,
            telegram.calls[-1].message_ids[0],
        )


def test_every_step_is_covered() -> None:
    assert [str(step) for step in FailedStep] == [
        "upload",
        "fetch",
        "render",
        "stamp",
        "message",
        "send",
        "schedule",
    ]


def test_pdf_run_reports_too(workdir: Path) -> None:
    (workdir / "in.pdf").write_bytes(b"%PDF-1.4")
    telegram = FakeTelegramClient()
    code = main(
        ["once", "--pdf", "in.pdf"], env(workdir), RenderFails(), None, FixedClock(NOW), telegram
    )
    assert code == 1
    assert errors_sent(telegram) == [
        "⚠️ kita-service: render failed — render: pdftoppm failed with exit code 1: broken"
    ]


# De-duplication.


def test_same_error_same_week_sent_once(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    clock = FixedClock(NOW)
    source = ListFails("list: rclone failed with exit code 3: directory not found")
    for _ in range(3):
        assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
        clock.set(clock.now() + timedelta(hours=1))
    assert len(errors_sent(telegram)) == 1
    # A different error is sent at once, …
    source.error = "list: rclone failed with exit code 1: connection refused"
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert len(errors_sent(telegram)) == 2
    # … the same error of another step too, …
    renderer = RenderFails(source.error)
    pdf = workdir / "in.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert main(["once", "--pdf", str(pdf)], env(workdir), renderer, None, clock, telegram) == 1
    assert errors_sent(telegram)[-1].startswith("⚠️ kita-service: render failed")
    assert len(errors_sent(telegram)) == 3
    # … and the first one again in the next ISO week.
    clock.set(NOW + timedelta(days=7))
    source.error = "list: rclone failed with exit code 3: directory not found"
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert len(errors_sent(telegram)) == 4


def test_same_error_sent_again_after_a_successful_run(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = FakeTelegramClient()
    clock = FixedClock(NOW)
    source = ListFails("list: rclone failed with exit code 3: directory not found")
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert "error message not sent: the same error was sent in 2026-W51" in capsys.readouterr().out
    assert len(errors_sent(telegram)) == 1
    assert main(["once"], env(workdir), FakeRenderer(1), FakeSource(), clock, telegram) == 0
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert len(errors_sent(telegram)) == 2


def test_rclone_timestamps_do_not_defeat_deduplication(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    clock = FixedClock(NOW)
    source = ListFails("list: rclone failed: 2026/12/14 18:00:01 ERROR : directory not found")
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    source.error = "list: rclone failed: 2026/12/14 19:00:07 ERROR : directory not found"
    assert main(["once"], env(workdir), FakeRenderer(1), source, clock, telegram) == 1
    assert errors_sent(telegram) == [
        "⚠️ kita-service: fetch failed — list: rclone failed: ERROR : directory not found"
    ]


# The error message itself fails, or must not leak secrets.


def test_failing_error_message_is_only_logged(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    telegram = MessageFails()
    source = ListFails("list: rclone failed")
    assert main(["once"], env(workdir), FakeRenderer(1), source, FixedClock(NOW), telegram) == 1
    out = capsys.readouterr().out
    assert "ERROR kita_service.notify: could not send the error message for step fetch" in out
    assert "telegram sendMessage failed 502: Bad Gateway" in out
    with Store(workdir / "state.db") as s:
        assert s.error_notifications() == []


def test_failing_store_is_only_logged(caplog: pytest.LogCaptureFixture) -> None:
    s = Store(":memory:")
    s.close()  # every query now fails
    telegram = FakeTelegramClient()
    n = Notifier(parse_config({}), s, FixedClock(NOW), telegram, CHAT)
    with caplog.at_level(logging.ERROR):
        assert notify_error(n, FailedStep.FETCH, "boom") is None
        assert notify_nothing_new_if_due(n, WEEK) is None
        run_succeeded(n)
    assert len([r for r in caplog.records if r.exc_info]) == 3


def test_token_never_in_error_text(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    other_token = "987654:AAH" + "x" * 32
    error = (
        f"render: failed for https://api.telegram.org/bot{TOKEN}/sendPhoto and bot{other_token}; "
        'rclone: {"access_token":"abcdEFGH1234","refresh_token":"zz99"}, pass = hunter2, '
        "Authorization: Bearer eyJhbGciOi.payload.sig, https://user:pw@example.com/x, "
        "key A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    )
    (workdir / "in.pdf").write_bytes(b"%PDF-1.4")
    renderer = RenderFails(error)
    code = main(
        ["once", "--pdf", "in.pdf"], env(workdir), renderer, None, FixedClock(NOW), telegram
    )
    assert code == 1
    (text,) = errors_sent(telegram)
    secrets = (
        TOKEN,
        "SECRET-token_value",
        other_token,
        "abcdEFGH1234",
        "zz99",
        "hunter2",
        "eyJhbGciOi",
        "user:pw",
        "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    )
    for secret in secrets:
        assert secret not in text
    assert "Authorization: Bearer ***" in text
    assert "https://***@example.com/x" in text
    # The log (stdout: the failure with its traceback) and stderr are redacted the same way.
    out, err = capsys.readouterr()
    assert "Traceback (most recent call last)" in out
    assert "render failed" in out
    for secret in secrets:
        assert secret not in out
        assert secret not in err
    assert "Authorization: Bearer ***" in out
    with Store(workdir / "state.db") as s:
        (record,) = s.error_notifications()
        assert TOKEN not in record.error


def test_error_text() -> None:
    assert error_text("line one\n  line two\t end") == "line one line two end"
    assert error_text(ValueError()) == "ValueError"
    assert error_text("") == "unknown error"
    assert error_text("secret xyz here", ["xyz"]) == "secret *** here"
    long = error_text("x" * 1000)
    assert len(long) == ERROR_LIMIT
    assert long.endswith("…")
    # Paths and file names stay readable.
    path = "fetch: rclone failed: /data/work/Wochenplan_KW51_final_2026.pdf: not found"
    assert error_text(path) == path


# reply_to, dry run, templates.


def notifier(
    s: Store, telegram: FakeTelegramClient | None, clock: FixedClock, **config
) -> Notifier:
    out: list[str] = []
    return Notifier(parse_config(config), s, clock, telegram, CHAT, (TOKEN,), out.append)


def test_reply_to_is_always_sent() -> None:
    telegram = FakeTelegramClient(first_id=50)
    with Store(":memory:") as s:
        n = notifier(s, telegram, FixedClock(NOW))
        assert notify_error(n, FailedStep.SEND, "boom") == 50
        assert notify_error(n, FailedStep.SEND, "boom") is None
        assert notify_error(n, FailedStep.SEND, "boom", reply_to=7) == 51
        assert notify_error(n, FailedStep.SEND, "boom", reply_to=8) == 52
        assert [c.reply_to for c in telegram.calls] == [None, 7, 8]
        assert [r.reply_to for r in s.error_notifications()] == [None, 7, 8]


def test_report_failure_logs_traceback(caplog: pytest.LogCaptureFixture) -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        n = notifier(s, telegram, FixedClock(NOW))
        with pytest.raises(StepFailed) as failed, failing_step(FailedStep.RENDER):
            raise RenderError(f"render: broken {TOKEN}")
        with caplog.at_level(logging.ERROR):
            assert report_failure(n, failed.value, reply_to=3) == 1
    (record,) = caplog.records
    assert record.getMessage() == "render failed: render: broken ***"
    assert record.exc_info is not None
    assert telegram.calls[0].text == "⚠️ kita-service: render failed — render: broken ***"
    assert telegram.calls[0].reply_to == 3


def test_innermost_step_names_the_failure() -> None:
    with (
        pytest.raises(StepFailed) as failed,
        failing_step(FailedStep.SEND),
        failing_step(FailedStep.RENDER),
    ):
        raise OSError("disk full")
    assert failed.value.step is FailedStep.RENDER
    assert isinstance(failed.value.cause, OSError)
    assert str(failed.value) == "disk full"


def test_dry_run_prints_the_error_message(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = ListFails("list: rclone failed")
    code = main(["once", "--dry-run"], env(workdir), FakeRenderer(1), source, FixedClock(NOW))
    assert code == 1
    out = capsys.readouterr().out
    expected = "  ⚠️ kita-service: fetch failed — list: rclone failed\n"
    assert f"Dry run: would send the error message:\n{expected}" in out
    assert not (workdir / "state.db").exists()


def test_error_template(workdir: Path) -> None:
    template = '"{{ date }} KW{{ iso_week }}: {{ step }} kaputt ({{ error }})"'
    (workdir / "config.toml").write_text(f"[errors]\ntemplate = {template}\n")
    telegram = FakeTelegramClient()
    source = ListFails("list: rclone failed")
    assert main(["once"], env(workdir), FakeRenderer(1), source, FixedClock(NOW), telegram) == 1
    assert errors_sent(telegram) == ["14.12.2026 KW51: fetch kaputt (list: rclone failed)"]


def test_error_template_failing_at_run_time_falls_back() -> None:
    # Fine for the example step (fetch), a division by zero for send.
    template = "{% if step == 'send' %}{{ 1 / 0 }}{% endif %}{{ error }}"
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        n = notifier(s, telegram, FixedClock(NOW), errors={"template": template})
        assert notify_error(n, FailedStep.SEND, "boom") == 1
    assert telegram.calls[0].text == "kita-service: send failed — boom"


def test_empty_error_template_sends_nothing() -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        n = notifier(s, telegram, FixedClock(NOW), errors={"template": ""})
        assert notify_error(n, FailedStep.FETCH, "boom") is None
    assert telegram.calls == []


# The "nothing new" notice.


def test_nothing_new_notice_once_per_week() -> None:
    telegram = FakeTelegramClient(first_id=10)
    clock = FixedClock(NOW)
    with Store(":memory:") as s:
        n = notifier(s, telegram, clock)
        assert notify_nothing_new_if_due(n, WEEK) == 10
        assert errors_sent(telegram) == ["Diese Woche keine neue PDF gefunden."]
        check = s.weekly_check(WEEK)
        assert check is not None
        assert (check.notice_sent_at, check.notice_message_id) == (NOW, 10)
        clock.set(NOW + timedelta(days=2))
        assert notify_nothing_new_if_due(n, WEEK) is None
        assert len(telegram.calls) == 1
        # The next week: a notice again.
        clock.set(NOW + timedelta(days=7))
        assert notify_nothing_new_if_due(n, IsoWeek(2026, 52)) == 11
        assert len(telegram.calls) == 2


def test_no_notice_after_an_ingest_post_in_the_week() -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        post = s.start_post(
            sha256="a" * 64,
            file_name="x.pdf",
            source=PostSource.INGEST,
            week=WEEK,
            started_at=NOW - timedelta(hours=3),
        )
        s.complete_post(post.id, NOW - timedelta(hours=3))
        assert notify_nothing_new_if_due(notifier(s, telegram, FixedClock(NOW)), WEEK) is None
        # An ingest post of the week before does not count.
        assert (
            notify_nothing_new_if_due(
                notifier(s, telegram, FixedClock(NOW + timedelta(days=7))), IsoWeek(2026, 52)
            )
            == 1
        )
    assert len(telegram.calls) == 1


def test_no_notice_when_the_check_posted(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        assert (
            notify_nothing_new_if_due(notifier(s, telegram, FixedClock(NOW)), WEEK, posted=1)
            is None
        )
    assert telegram.calls == []


def test_incomplete_post_does_not_count() -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        s.start_post(
            sha256="a" * 64, file_name="x.pdf", source=PostSource.CHECK, week=WEEK, started_at=NOW
        )
        assert notify_nothing_new_if_due(notifier(s, telegram, FixedClock(NOW)), WEEK) == 1


def test_source_missing_is_the_notice_not_an_error(workdir: Path) -> None:
    """No file matches at all (`SourceMissing`): the check completes, the notice goes out."""
    source = FakeSource()
    source.add("old.pdf", NOW - timedelta(days=60))
    source.add("notes.txt", NOW)
    telegram = FakeTelegramClient()
    clock = FixedClock(NOW)
    with Store(":memory:") as s:
        p = Pipeline(parse_config({}), s, FakeRenderer(1), clock, telegram, CHAT, lambda _: None)
        result = check(p, source, workdir / "work", workdir / "out")
        assert result.posted == []
        n = notifier(s, telegram, clock)
        assert notify_nothing_new_if_due(n, WEEK, posted=len(result.posted)) == 1
    assert errors_sent(telegram) == ["Diese Woche keine neue PDF gefunden."]


def test_once_sends_no_notice(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    code = main(["once"], env(workdir), FakeRenderer(1), FakeSource(), FixedClock(NOW), telegram)
    assert code == 0
    assert "nothing new" in capsys.readouterr().out
    assert telegram.calls == []


def test_failing_notice_is_logged_and_stays_due(caplog: pytest.LogCaptureFixture) -> None:
    with Store(":memory:") as s:
        with caplog.at_level(logging.ERROR):
            assert (
                notify_nothing_new_if_due(notifier(s, MessageFails(), FixedClock(NOW)), WEEK)
                is None
            )
        assert "could not send the 'nothing new' notice for 2026-W51" in caplog.text
        assert not s.nothing_new_notice_sent(WEEK)
        telegram = FakeTelegramClient()
        assert notify_nothing_new_if_due(notifier(s, telegram, FixedClock(NOW)), WEEK) == 1


def test_notice_template_and_dry_run() -> None:
    out: list[str] = []
    with Store(":memory:") as s:
        config = parse_config({"notices": {"nothing_new": "KW {{ iso_week }}: nichts Neues"}})
        n = Notifier(config, s, FixedClock(NOW), None, "", (), out.append)
        assert notify_nothing_new_if_due(n, WEEK) is None
        assert not s.nothing_new_notice_sent(WEEK)
    assert out == ["Dry run: would send the notice:", "  KW 51: nichts Neues"]


def test_empty_notice_template_sends_nothing() -> None:
    telegram = FakeTelegramClient()
    with Store(":memory:") as s:
        n = notifier(s, telegram, FixedClock(NOW), notices={"nothing_new": ""})
        assert notify_nothing_new_if_due(n, WEEK) is None
        assert not s.nothing_new_notice_sent(WEEK)
    assert telegram.calls == []


def test_unknown_notice_variable_exit_2(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[notices]\nnothing_new = "{{ file_name }}"\n')
    assert main(["check-config"], {}) == 2
    assert "notices.nothing_new: unknown template variable(s) file_name" in capsys.readouterr().err
    assert main(["once", "--dry-run"], env(workdir), FakeRenderer(1), FakeSource()) == 2
