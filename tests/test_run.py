"""`kita-service run` (signals, wiring) and the schedule lines of `check-config`."""

import asyncio
import os
import signal
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.cli import main
from kita_service.clock import FixedClock, IsoWeek
from kita_service.store import Store
from kita_service.telegram import FakeTelegramClient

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
    assert [call.method for call in telegram.calls] == ["sendPhoto", "sendDocument"]
    with Store(workdir / "state.db") as store:
        assert store.check_completed(IsoWeek(2026, 50))
    out = capsys.readouterr().out
    assert "kita-service" in out
    assert "weekly check on sunday at 18:00 (Europe/Berlin), catch-up 48h" in out
    assert "shutting down" in out
    # The default handlers are back after `run`.
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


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
