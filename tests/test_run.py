"""`kita-service run` (signals, wiring) and the schedule lines of `check-config`."""

import asyncio
import os
import signal
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.cli import main
from kita_service.clock import FixedClock, IsoWeek
from kita_service.store import Store
from kita_service.telegram import FakeTelegramClient, Update, parse_update

BERLIN = ZoneInfo("Europe/Berlin")
SLOT = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)
EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()


@pytest.fixture(autouse=True)
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(EXAMPLE)
    return tmp_path


def env(workdir: Path, **extra: str) -> dict[str, str]:
    return {
        "KITA_RCLONE_REMOTE": "pcloud:",
        "KITA_WORK_DIR": str(workdir / "work"),
        "KITA_DB": str(workdir / "state.db"),
        "KITA_HEALTH_PORT": "0",
        "TELEGRAM_BOT_TOKEN": "123456:SECRET-token_value",
        "TELEGRAM_CHAT_ID": "42",
        **extra,
    }


class SignalClock(FixedClock):
    """Sends `sig` to this process on the `after`-th sleep, from inside the event loop."""

    def __init__(self, moment: datetime, sig: signal.Signals, after: int = 2) -> None:
        super().__init__(moment)
        self.sig = sig
        self.after = after
        self.sleeps = 0

    async def sleep(self, delay: timedelta) -> None:
        self.sleeps += 1
        if self.sleeps == self.after:
            os.kill(os.getpid(), self.sig)
        await super().sleep(delay)
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_signal_ends_run_with_exit_0(
    workdir: Path, sig: signal.Signals, capsys: pytest.CaptureFixture[str]
) -> None:
    source = FakeSource()
    source.add("a.pdf", SLOT - timedelta(days=1), b"%PDF a")
    telegram = FakeTelegramClient()
    clock = SignalClock(SLOT, sig)
    assert main(["run"], env(workdir), FakeRenderer(1), source, clock, telegram) == 0
    assert clock.sleeps == 2
    # The default config asks for a note first: one question, page 1 with the button.
    (question,) = telegram.calls
    assert question.method == "sendPhoto"
    assert question.buttons == (("Ohne Notiz", "nonote:1"),)
    with Store(workdir / "state.db") as store:
        assert store.check_completed(IsoWeek(2026, 50))
        assert [n.question_message_id for n in store.open_pending_notes()] == [1]
    out = capsys.readouterr().out
    assert "kita-service" in out
    assert "weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h" in out
    assert "shutting down" in out
    # The default handlers are back after `run`.
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


class WaitingClock(FixedClock):
    """On the first sleep, waits (at most 5 s) until `done()` holds, then sends SIGTERM."""

    def __init__(self, moment: datetime, done: Callable[[], bool]) -> None:
        super().__init__(moment)
        self.done = done

    async def sleep(self, delay: timedelta) -> None:
        for _ in range(500):
            if self.done():
                break
            await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)
        await super().sleep(delay)
        await asyncio.sleep(0.01)


def ingest_update(update_id: int, chat: int = 42) -> Update:
    parsed = parse_update(
        {
            "update_id": update_id,
            "message": {
                "message_id": 7,
                "chat": {"id": chat, "type": "private"},
                "caption": "/ingest Sommerfest",
                "caption_entities": [{"type": "bot_command", "offset": 0, "length": 7}],
                "document": {
                    "file_id": "f1",
                    "file_name": "Plan.pdf",
                    "mime_type": "application/pdf",
                },
            },
        }
    )
    assert parsed is not None
    return parsed


def test_run_answers_ingest(workdir: Path) -> None:
    telegram = FakeTelegramClient()
    telegram.files["f1"] = b"%PDF-1.4 plan"
    telegram.updates = [ingest_update(30, chat=666), ingest_update(31)]
    # Wednesday: no weekly check is due, nothing but the ingest is sent.
    clock = WaitingClock(
        datetime(2026, 12, 16, 12, 0, tzinfo=BERLIN),
        lambda: (
            any(call.method == "sendDocument" for call in telegram.calls)
            and len(telegram.polls) >= 2
        ),
    )
    source = FakeSource()
    assert main(["run"], env(workdir), FakeRenderer(1), source, clock, telegram) == 0
    assert [call.method for call in telegram.calls] == ["sendMessage", "sendPhoto", "sendDocument"]
    assert telegram.calls[1].caption == "KW 51/2026 Sommerfest"
    assert [f.path for f in source.uploaded] == ["2026-KW51_Plan.pdf"]
    assert telegram.commands is not None
    assert telegram.polls[1][0] == 32
    with Store(workdir / "state.db") as store:
        assert store.last_update_id() == 31
        assert len(store.posts()) == 1


def test_run_without_the_bot(workdir: Path) -> None:
    (workdir / "config.toml").write_text("[bot]\nenabled = false\n")
    telegram = FakeTelegramClient()
    telegram.updates = [ingest_update(1)]
    clock = SignalClock(datetime(2026, 12, 16, 12, 0, tzinfo=BERLIN), signal.SIGTERM)
    assert main(["run"], env(workdir), FakeRenderer(1), FakeSource(), clock, telegram) == 0
    assert telegram.polls == []
    assert telegram.commands is None
    assert telegram.calls == []


def test_run_needs_telegram(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environ = env(workdir)
    del environ["TELEGRAM_BOT_TOKEN"]
    assert main(["run"], environ, FakeRenderer(1), FakeSource(), FixedClock(SLOT)) == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_run_needs_the_remote(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environ = env(workdir)
    del environ["KITA_RCLONE_REMOTE"]
    assert main(["run"], environ, FakeRenderer(1), None, FixedClock(SLOT)) == 2
    assert "KITA_RCLONE_REMOTE is not set" in capsys.readouterr().err


# --- check-config -------------------------------------------------------------------------------


def test_check_config_schedule(capsys: pytest.CaptureFixture[str]) -> None:
    clock = FixedClock(datetime(2026, 12, 14, 9, 0, tzinfo=BERLIN))
    assert main(["check-config"], {}, None, None, clock) == 0
    out = capsys.readouterr().out
    assert (
        "Schedule: weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h, "
        "retry every 30m, tick 1m"
    ) in out
    assert "Next scheduled check: 2026-12-20 18:00 CET" in out
    assert "Health endpoint: port 8081, path /health" in out
    assert "Bot: on in run: /ingest, /check, /help, /version; long polling with timeout 50s" in out
    assert "Warning" not in out


def test_check_config_custom_schedule(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text(
        '[schedule]\nweekday = "Monday"\ntime = "07:00"\ncatch_up = "1d12h"\n'
    )
    clock = FixedClock(datetime(2026, 12, 14, 9, 0, tzinfo=BERLIN))
    assert main(["check-config"], {"KITA_HEALTH_PORT": "0"}, None, None, clock) == 0
    out = capsys.readouterr().out
    assert "weekly check on monday at 07:00 (Europe/Berlin), catch-up 36h" in out
    assert "Next scheduled check: 2026-12-21 07:00 CET" in out
    assert "Health endpoint: off" in out


def test_check_config_bot_off(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text("[bot]\nenabled = false\n")
    assert main(["check-config"], {}) == 0
    assert "Bot: off (run reads no commands)" in capsys.readouterr().out


def test_check_config_warns_about_max_age(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text("[source]\nmax_age_days = 8\n")
    assert main(["check-config"], {}) == 0
    assert (
        "Warning: source.max_age_days (8) is shorter than one week plus schedule.catch_up "
        "(9 days): a file can age out between two weekly checks"
    ) in capsys.readouterr().out


def test_check_config_bad_schedule(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[schedule]\nweekday = "someday"\n')
    assert main(["check-config"], {}) == 2
    assert "schedule.weekday: must be one of monday" in capsys.readouterr().err
