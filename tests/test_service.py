"""The reconcile loop: fixed clock, fake source, renderer and Telegram client."""

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource

from kita_service.clock import FixedClock, IsoWeek
from kita_service.config import Config, parse_config
from kita_service.notify import Notifier
from kita_service.pipeline import Pipeline
from kita_service.service import Service
from kita_service.source import RemoteFiles, SourceError
from kita_service.store import PostSource, Store
from kita_service.telegram import FakeTelegramClient

BERLIN = ZoneInfo("Europe/Berlin")
CONFIG = parse_config({})  # Sunday 18:00, catch-up 48h, retry 30m, tick 60s
W50 = IsoWeek(2026, 50)
SLOT = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)
END = SLOT + timedelta(hours=48)
CHAT = "42"


def service(
    tmp_path: Path,
    store: Store,
    source: FakeSource,
    telegram: FakeTelegramClient,
    clock: FixedClock,
    config: Config = CONFIG,
) -> Service:
    pipeline = Pipeline(config, store, FakeRenderer(2), clock, telegram, CHAT)
    notifier = Notifier(config, store, clock, telegram, CHAT)
    work = tmp_path / "work"
    return Service(config, store, pipeline, notifier, source, work, work / "pages", clock)


def run_ticks(s: Service, ticks: int) -> None:
    """Run the loop until `ticks` ticks have finished."""
    stop = asyncio.Event()
    count = 0

    async def stop_after(now: datetime) -> None:
        nonlocal count
        count += 1
        if count >= ticks:
            stop.set()

    s.jobs.append(stop_after)
    asyncio.run(s.run(stop))
    s.jobs.remove(stop_after)


def texts(telegram: FakeTelegramClient) -> list[str]:
    return [call.text or "" for call in telegram.calls if call.method == "sendMessage"]


def sent_files(telegram: FakeTelegramClient) -> list[str]:
    return [call.files[-1].name for call in telegram.calls if call.files]


def two_files() -> FakeSource:
    source = FakeSource()
    source.add("b.pdf", SLOT - timedelta(days=1), b"%PDF b")
    source.add("a.pdf", SLOT - timedelta(days=2), b"%PDF a")
    return source


def test_catch_up_posts_new_files_oldest_first_once(tmp_path: Path) -> None:
    clock = FixedClock(SLOT + timedelta(hours=1))
    telegram = FakeTelegramClient()
    with Store(":memory:") as store:
        s = service(tmp_path, store, two_files(), telegram, clock)
        run_ticks(s, 10)
        assert sent_files(telegram) == ["page-2.jpg", "a.pdf", "page-2.jpg", "b.pdf"]
        assert texts(telegram) == []  # no notice, no error
        check = store.weekly_check(W50)
        assert check is not None
        assert check.completed_at == SLOT + timedelta(hours=1)
        assert check.posted == 2
        # Ten minutes later, and after a restart: nothing more.
        assert clock.now() == SLOT + timedelta(hours=1, minutes=10)
        run_ticks(service(tmp_path, store, two_files(), telegram, clock), 3)
        assert len(telegram.calls) == 4
        assert s.health.last_check is not None
        assert (s.health.last_check.outcome, s.health.last_check.posted) == ("completed", 2)


def test_after_the_catch_up_window_posts_nothing_and_notifies_once(tmp_path: Path) -> None:
    """The host was off over the whole window: the service had run before the slot."""
    clock = FixedClock(END + timedelta(hours=1))
    telegram = FakeTelegramClient()
    source = two_files()
    with Store(":memory:") as store:
        store.record_first_run(SLOT - timedelta(days=30))
        run_ticks(service(tmp_path, store, source, telegram, clock), 5)
        run_ticks(service(tmp_path, store, source, telegram, clock), 5)  # a restart
        (text,) = texts(telegram)
        assert text.startswith(
            "⚠️ kita-service: schedule failed — the weekly check for 2026-W50 did not complete "
            "before its catch-up window ended (2026-12-15 18:00 CET)"
        )
        assert sent_files(telegram) == []
        assert source.copied == []
        check = store.weekly_check(W50)
        assert check is not None
        assert check.missed_reported_at == END + timedelta(hours=1)
        assert check.completed_at is None
        # The files are posted by the next week's check.
        clock.set(SLOT + timedelta(days=7))
        run_ticks(service(tmp_path, store, source, telegram, clock), 1)
        assert sent_files(telegram) == ["page-2.jpg", "a.pdf", "page-2.jpg", "b.pdf"]


def test_fresh_install_after_the_window_sends_and_records_nothing(tmp_path: Path) -> None:
    clock = FixedClock(END + timedelta(hours=1))
    telegram = FakeTelegramClient()
    source = two_files()
    with Store(":memory:") as store:
        run_ticks(service(tmp_path, store, source, telegram, clock), 5)
        assert telegram.calls == []
        assert source.copied == []
        assert store.weekly_check(W50) is None
        assert store.first_run() == END + timedelta(hours=1)
        # The next slot runs as usual, and posts the files.
        clock.set(SLOT + timedelta(days=7))
        run_ticks(service(tmp_path, store, source, telegram, clock), 1)
        assert sent_files(telegram) == ["page-2.jpg", "a.pdf", "page-2.jpg", "b.pdf"]
        assert store.first_run() == END + timedelta(hours=1)  # recorded once


def test_fresh_install_inside_the_window_runs_the_check(tmp_path: Path) -> None:
    clock = FixedClock(END - timedelta(hours=1))
    telegram = FakeTelegramClient()
    with Store(":memory:") as store:
        run_ticks(service(tmp_path, store, two_files(), telegram, clock), 3)
        assert sent_files(telegram) == ["page-2.jpg", "a.pdf", "page-2.jpg", "b.pdf"]
        assert store.check_completed(W50)


def test_nothing_new_sends_one_notice(tmp_path: Path) -> None:
    clock = FixedClock(SLOT)
    telegram = FakeTelegramClient()
    with Store(":memory:") as store:
        run_ticks(service(tmp_path, store, FakeSource(), telegram, clock), 5)
        assert texts(telegram) == ["Diese Woche keine neue PDF gefunden."]
        check = store.weekly_check(W50)
        assert check is not None
        assert check.posted == 0
        assert check.notice_sent_at == SLOT


def test_nothing_new_after_an_ingest_post_sends_no_notice(tmp_path: Path) -> None:
    clock = FixedClock(SLOT)
    telegram = FakeTelegramClient()
    with Store(":memory:") as store:
        post = store.start_post(
            sha256="ab" * 32,
            file_name="ingested.pdf",
            source=PostSource.INGEST,
            week=W50,
            started_at=SLOT - timedelta(days=1),
        )
        store.complete_post(post.id, SLOT - timedelta(days=1))
        run_ticks(service(tmp_path, store, FakeSource(), telegram, clock), 5)
        assert telegram.calls == []
        assert store.check_completed(W50)


class FailingOnce(FakeSource):
    def __init__(self) -> None:
        super().__init__()
        self.failures = 1

    def list(self, folder: str = "") -> RemoteFiles:
        if self.failures:
            self.failures -= 1
            raise SourceError("list: rclone failed with exit code 1: network down")
        return super().list(folder)


def test_failed_check_is_reported_and_retried(tmp_path: Path) -> None:
    clock = FixedClock(SLOT)
    telegram = FakeTelegramClient()
    source = FailingOnce()
    source.add("a.pdf", SLOT - timedelta(days=1), b"%PDF a")
    with Store(":memory:") as store:
        s = service(tmp_path, store, source, telegram, clock)
        run_ticks(s, 10)
        (text,) = texts(telegram)
        assert text.startswith("⚠️ kita-service: fetch failed — list: rclone failed")
        assert sent_files(telegram) == []
        assert not store.check_completed(W50)
        assert s.health.last_check is not None
        assert (s.health.last_check.outcome, s.health.last_check.step) == ("failed", "fetch")
        # 30 minutes after the attempt, the check is tried again and succeeds.
        run_ticks(s, 25)
        assert sent_files(telegram) == ["page-2.jpg", "a.pdf"]
        check = store.weekly_check(W50)
        assert check is not None
        assert check.completed_at == SLOT + timedelta(minutes=30)
        assert store.error_notifications()[0].resolved_at == SLOT + timedelta(minutes=30)


def test_failing_job_is_logged_and_the_loop_goes_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clock = FixedClock(SLOT - timedelta(hours=1))
    calls: list[datetime] = []

    async def broken(now: datetime) -> None:
        calls.append(now)
        raise RuntimeError("boom")

    with Store(":memory:") as store:
        s = service(tmp_path, store, FakeSource(), FakeTelegramClient(), clock)
        s.jobs.append(broken)
        with caplog.at_level(logging.ERROR):
            run_ticks(s, 3)
        assert calls == [SLOT - timedelta(hours=1, minutes=-n) for n in range(3)]
        assert "tick job broken failed" in caplog.text
        assert s.health.last_tick is None  # no tick finished without an error


def test_task_next_to_the_loop(tmp_path: Path) -> None:
    clock = FixedClock(SLOT - timedelta(hours=1))
    seen: list[str] = []

    async def task(stop: asyncio.Event) -> None:
        seen.append("started")
        await stop.wait()
        seen.append("stopped")

    async def failing(stop: asyncio.Event) -> None:
        raise ValueError("poller broke")

    with Store(":memory:") as store:
        s = service(tmp_path, store, FakeSource(), FakeTelegramClient(), clock)
        stop = asyncio.Event()

        async def stop_soon(now: datetime) -> None:
            if now >= SLOT - timedelta(minutes=58):
                stop.set()

        s.jobs.append(stop_soon)
        asyncio.run(s.run(stop, [task]))
        assert seen == ["started", "stopped"]  # the task saw the stop and ended
        with pytest.raises(ValueError, match="poller broke"):
            asyncio.run(s.run(asyncio.Event(), [failing]))


def test_locked_runs_in_a_thread_one_at_a_time(tmp_path: Path) -> None:
    with Store(":memory:") as store:
        s = service(tmp_path, store, FakeSource(), FakeTelegramClient(), FixedClock(SLOT))
        active: list[int] = []
        overlap: list[bool] = []

        def work(n: int) -> int:
            active.append(n)
            overlap.append(len(active) > 1)
            active.remove(n)
            return n * 2

        async def both() -> list[int]:
            return list(await asyncio.gather(s.locked(work, 1), s.locked(work, 2)))

        assert asyncio.run(both()) == [2, 4]
        assert overlap == [False, False]


def test_store_usable_from_the_worker_thread(tmp_path: Path) -> None:
    with Store(tmp_path / "state.db") as store:
        s = service(tmp_path, store, FakeSource(), FakeTelegramClient(), FixedClock(SLOT))
        asyncio.run(s.locked(store.record_check_attempt, W50, SLOT))
        assert store.last_check_attempt(W50) == SLOT
