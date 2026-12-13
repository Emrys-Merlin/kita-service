"""`due`: when the weekly check runs, with a fixed time (no clock, no loop)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kita_service.clock import IsoWeek
from kita_service.config import Config, parse_config
from kita_service.schedule import Action, due, latest_slot, next_slot, slot_of
from kita_service.store import PostSource, Store

BERLIN = ZoneInfo("Europe/Berlin")
CONFIG = parse_config({})  # Sunday 18:00, catch-up 48h, retry 30m
W50 = IsoWeek(2026, 50)
SLOT = datetime(2026, 12, 13, 18, 0, tzinfo=BERLIN)  # Sunday of 2026-W50
END = SLOT + timedelta(hours=48)
NEXT = datetime(2026, 12, 20, 18, 0, tzinfo=BERLIN)


@pytest.fixture
def store() -> Iterator[Store]:
    with Store(":memory:") as s:
        yield s


def schedule(**values: str) -> Config:
    return parse_config({"schedule": values})


def test_before_the_slot_waits_for_it(store: Store) -> None:
    store.record_check_completed(IsoWeek(2026, 49), SLOT - timedelta(days=7), 1)
    decision = due(CONFIG, store, SLOT - timedelta(minutes=1))
    assert decision.action is Action.WAIT
    assert decision.week == IsoWeek(2026, 49)
    assert decision.until == SLOT


def test_at_the_slot_runs(store: Store) -> None:
    decision = due(CONFIG, store, SLOT)
    assert (decision.action, decision.week, decision.slot) == (Action.RUN, W50, SLOT)
    assert decision.until == END


def test_within_catch_up_runs_for_the_slots_week(store: Store) -> None:
    """Monday is already the next ISO week; the check is still the one of Sunday's week."""
    monday = datetime(2026, 12, 14, 9, 0, tzinfo=BERLIN)
    assert IsoWeek.of(monday, BERLIN) == IsoWeek(2026, 51)
    decision = due(CONFIG, store, monday)
    assert (decision.action, decision.week) == (Action.RUN, W50)
    assert due(CONFIG, store, END - timedelta(seconds=1)).action is Action.RUN


def test_after_catch_up_missed_once(store: Store) -> None:
    store.record_first_run(SLOT - timedelta(days=30))  # the host was off over the window
    decision = due(CONFIG, store, END)
    assert (decision.action, decision.week, decision.until) == (Action.MISSED, W50, END)
    store.record_missed_reported(W50, END)
    decision = due(CONFIG, store, END + timedelta(hours=1))
    assert (decision.action, decision.until) == (Action.WAIT, NEXT)


def test_completed_this_week_waits_for_next_slot(store: Store) -> None:
    store.record_check_attempt(W50, SLOT)
    store.record_check_completed(W50, SLOT + timedelta(minutes=1), 0)
    for now in (SLOT + timedelta(minutes=2), END + timedelta(hours=1)):
        decision = due(CONFIG, store, now)
        assert (decision.action, decision.week, decision.until) == (Action.WAIT, W50, NEXT)
    assert due(CONFIG, store, NEXT).action is Action.RUN
    assert due(CONFIG, store, NEXT).week == IsoWeek(2026, 51)


def test_retry_interval(store: Store) -> None:
    store.record_check_attempt(W50, SLOT)
    decision = due(CONFIG, store, SLOT + timedelta(minutes=29))
    assert (decision.action, decision.until) == (Action.WAIT, SLOT + timedelta(minutes=30))
    assert due(CONFIG, store, SLOT + timedelta(minutes=30)).action is Action.RUN


def test_retry_after_the_window_is_missed(store: Store) -> None:
    store.record_first_run(SLOT)
    store.record_check_attempt(W50, END - timedelta(minutes=10))
    decision = due(CONFIG, store, END - timedelta(minutes=5))
    assert (decision.action, decision.until) == (Action.WAIT, END)
    assert due(CONFIG, store, END).action is Action.MISSED


def test_ingest_post_does_not_complete_the_check(store: Store) -> None:
    """A file put into the folder by hand is still posted: only the check's row counts."""
    post = store.start_post(
        sha256="ab" * 32,
        file_name="ingested.pdf",
        source=PostSource.INGEST,
        week=W50,
        started_at=SLOT - timedelta(days=2),
    )
    store.complete_post(post.id, SLOT - timedelta(days=2))
    store.record_nothing_new_notice(W50, SLOT - timedelta(days=1), 7)
    assert due(CONFIG, store, SLOT).action is Action.RUN


def test_window_ended_before_the_first_run_is_ignored(store: Store) -> None:
    """A new installation: the week before it is not reported as missed."""
    now = datetime(2026, 12, 18, 12, 0, tzinfo=BERLIN)
    for first_run in (None, now, END):
        if first_run is not None:
            store.record_first_run(first_run)
        decision = due(CONFIG, store, now)
        assert (decision.action, decision.week, decision.until) == (Action.WAIT, W50, NEXT)


def test_window_open_at_the_first_run_is_missed(store: Store) -> None:
    store.record_first_run(END - timedelta(seconds=1))
    assert due(CONFIG, store, END).action is Action.MISSED


def test_first_run_is_recorded_once(store: Store) -> None:
    assert store.first_run() is None
    store.record_first_run(SLOT)
    store.record_first_run(SLOT + timedelta(days=1))
    assert store.first_run() == SLOT


def test_now_in_any_timezone(store: Store) -> None:
    assert due(CONFIG, store, SLOT.astimezone(UTC)).action is Action.RUN
    assert due(CONFIG, store, SLOT.astimezone(UTC) - timedelta(seconds=1)).week == IsoWeek(2026, 49)


# DST: the slot stays at the wall-clock time in the config timezone.


def test_spring_switch() -> None:
    """2026-03-29: clocks go from 02:00 CET to 03:00 CEST."""
    week = IsoWeek(2026, 13)
    slot = slot_of(CONFIG.schedule, BERLIN, week)
    assert slot.astimezone(UTC) == datetime(2026, 3, 29, 16, 0, tzinfo=UTC)  # 18:00 CEST
    before = slot_of(CONFIG.schedule, BERLIN, IsoWeek(2026, 12))
    assert before.astimezone(UTC) == datetime(2026, 3, 22, 17, 0, tzinfo=UTC)  # 18:00 CET
    assert slot.astimezone(UTC) - before.astimezone(UTC) == timedelta(hours=167)
    with Store(":memory:") as store:
        just_before = datetime(2026, 3, 29, 15, 59, tzinfo=UTC)
        assert due(CONFIG, store, just_before).week == IsoWeek(2026, 12)
        decision = due(CONFIG, store, datetime(2026, 3, 29, 16, 0, tzinfo=UTC))
        assert (decision.action, decision.week) == (Action.RUN, week)
        assert decision.until == datetime(2026, 3, 31, 16, 0, tzinfo=UTC)


def test_spring_switch_skipped_time() -> None:
    """02:30 does not exist on 2026-03-29: the slot falls an hour later, 03:30 CEST."""
    config = schedule(time="02:30")
    slot = slot_of(config.schedule, BERLIN, IsoWeek(2026, 13))
    assert slot.astimezone(UTC) == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    with Store(":memory:") as store:
        store.record_first_run(datetime(2026, 3, 1, tzinfo=UTC))
        assert due(config, store, datetime(2026, 3, 29, 1, 29, tzinfo=UTC)).action is Action.MISSED
        assert due(config, store, datetime(2026, 3, 29, 1, 30, tzinfo=UTC)).action is Action.RUN


def test_autumn_switch() -> None:
    """2026-10-25: clocks go from 03:00 CEST back to 02:00 CET."""
    week = IsoWeek(2026, 43)
    slot = slot_of(CONFIG.schedule, BERLIN, week)
    assert slot.astimezone(UTC) == datetime(2026, 10, 25, 17, 0, tzinfo=UTC)  # 18:00 CET
    before = slot_of(CONFIG.schedule, BERLIN, IsoWeek(2026, 42))
    assert slot.astimezone(UTC) - before.astimezone(UTC) == timedelta(hours=169)
    assert next_slot(CONFIG.schedule, BERLIN, before) == slot
    with Store(":memory:") as store:
        # 16:30 UTC is 17:30 CET: still before the slot, although it would be 18:30 in CEST.
        assert due(CONFIG, store, datetime(2026, 10, 25, 16, 30, tzinfo=UTC)).week == IsoWeek(
            2026, 42
        )
        decision = due(CONFIG, store, datetime(2026, 10, 25, 17, 0, tzinfo=UTC))
        assert (decision.action, decision.week) == (Action.RUN, week)


def test_autumn_switch_repeated_time() -> None:
    """02:30 happens twice on 2026-10-25: the slot is the first one, 02:30 CEST."""
    config = schedule(time="02:30")
    slot = slot_of(config.schedule, BERLIN, IsoWeek(2026, 43))
    assert slot.astimezone(UTC) == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    with Store(":memory:") as store:
        # The second 02:30 (CET) is an hour later: the check is running by then.
        assert due(config, store, datetime(2026, 10, 25, 1, 30, tzinfo=UTC)).action is Action.RUN


# ISO week 53.


def test_iso_week_53() -> None:
    """2026 has 53 ISO weeks; W53's Sunday is 2027-01-03 and its catch-up is in 2027-W01."""
    week = IsoWeek(2026, 53)
    slot = slot_of(CONFIG.schedule, BERLIN, week)
    assert slot == datetime(2027, 1, 3, 18, 0, tzinfo=BERLIN)
    with Store(":memory:") as store:
        new_year = datetime(2027, 1, 1, 12, 0, tzinfo=BERLIN)
        store.record_check_completed(IsoWeek(2026, 52), new_year, 0)
        assert due(CONFIG, store, new_year).until == slot
        monday = datetime(2027, 1, 4, 9, 0, tzinfo=BERLIN)
        assert IsoWeek.of(monday, BERLIN) == IsoWeek(2027, 1)
        decision = due(CONFIG, store, monday)
        assert (decision.action, decision.week) == (Action.RUN, week)
        store.record_check_completed(week, monday, 1)
        decision = due(CONFIG, store, monday)
        assert decision.until == datetime(2027, 1, 10, 18, 0, tzinfo=BERLIN)
        assert due(CONFIG, store, decision.until).week == IsoWeek(2027, 1)


def test_iso_week_53_monday_slot() -> None:
    """A Monday slot: 2026-12-28 is W53, 2027-01-04 is W01."""
    config = schedule(weekday="monday", time="07:00")
    assert latest_slot(config.schedule, BERLIN, datetime(2027, 1, 2, tzinfo=BERLIN)) == datetime(
        2026, 12, 28, 7, 0, tzinfo=BERLIN
    )
    with Store(":memory:") as store:
        decision = due(config, store, datetime(2026, 12, 28, 8, 0, tzinfo=BERLIN))
        assert decision.week == IsoWeek(2026, 53)
        decision = due(config, store, datetime(2027, 1, 4, 7, 0, tzinfo=BERLIN))
        assert decision.week == IsoWeek(2027, 1)
