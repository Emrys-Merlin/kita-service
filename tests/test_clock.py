import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kita_service.clock import FixedClock, IsoWeek


def test_fixed_clock_stands_still_until_moved() -> None:
    start = datetime(2026, 10, 6, 16, 0, tzinfo=UTC)
    clock = FixedClock(start)
    assert clock.now() == clock.now() == start
    clock.set(start + timedelta(days=1))
    assert clock.now() == start + timedelta(days=1)


def test_fixed_clock_rejects_naive_datetimes() -> None:
    with pytest.raises(ValueError, match="naive"):
        FixedClock(datetime(2026, 10, 6, 16, 0))  # noqa: DTZ001 — naive on purpose


def test_fixed_clock_sleep_advances_the_time() -> None:
    start = datetime(2026, 10, 6, 16, 0, tzinfo=UTC)
    clock = FixedClock(start)
    asyncio.run(clock.sleep(timedelta(seconds=60)))
    assert clock.now() == start + timedelta(seconds=60)


@pytest.mark.parametrize(
    ("moment", "week", "text"),
    [
        (datetime(2026, 12, 14, 12, tzinfo=UTC), IsoWeek(2026, 51), "2026-W51"),
        # Sunday 23:30 UTC is already Monday in Berlin: the next week.
        (datetime(2026, 12, 20, 23, 30, tzinfo=UTC), IsoWeek(2026, 52), "2026-W52"),
        # 1 January 2027 is a Friday: still week 53 of 2026.
        (datetime(2027, 1, 1, 12, tzinfo=UTC), IsoWeek(2026, 53), "2026-W53"),
        (datetime(2027, 1, 4, 12, tzinfo=UTC), IsoWeek(2027, 1), "2027-W01"),
    ],
)
def test_iso_week(moment: datetime, week: IsoWeek, text: str) -> None:
    assert IsoWeek.of(moment, ZoneInfo("Europe/Berlin")) == week
    assert str(week) == text
