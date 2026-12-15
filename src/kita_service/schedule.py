"""When the weekly folder check is due: a pure function of (config, state, now).

The **slot** of an ISO week is `[schedule] weekday` at `[schedule] time` in that week, on the
config timezone's wall clock (so it stays at 18:00 across both DST switches). On every tick the
service asks `due` about the **latest slot at or before now** — which can be last week's: a
Sunday slot's catch-up window reaches into the next ISO week. The check of that slot's week is

- **run now** if `slot <= now < slot + catch_up`, the week's check has not completed and its
  last attempt (if any) was at least `retry_interval` ago;
- **missed** once `now >= slot + catch_up` without a completed check, until that is reported —
  but only if the service first ran before the window ended: a new installation does not
  report weeks from before it (the slot is then ignored);
- otherwise **wait**, until the moment the answer can change (`Decision.until`).

Only the week's `weekly_checks` row counts: posts from `/ingest` or an on-demand check do not
complete the weekly check.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from zoneinfo import ZoneInfo

from kita_service.clock import IsoWeek, to_utc
from kita_service.config import Config, ScheduleConfig
from kita_service.store import WeeklyCheck

WEEK = timedelta(days=7)


class Action(StrEnum):
    RUN = "run"
    """Run the week's check now."""
    WAIT = "wait"
    """Nothing to do until `Decision.until`."""
    MISSED = "missed"
    """The catch-up window ended without a completed check: report it (once)."""


@dataclass(frozen=True)
class Decision:
    """What `due` decided about the check of `week`, whose slot is `slot`."""

    action: Action
    week: IsoWeek
    slot: datetime
    until: datetime
    """RUN, MISSED: the end of the catch-up window. WAIT: when the answer can change next."""
    reason: str


class WeeklyChecks(Protocol):
    """The part of the state `due` reads (`kita_service.store.Store` has it)."""

    def weekly_check(self, week: IsoWeek) -> WeeklyCheck | None: ...

    def first_run(self) -> datetime | None:
        """When the service first ran; None if never (then it is running for the first time)."""
        ...


def slot_of(schedule: ScheduleConfig, timezone: ZoneInfo, week: IsoWeek) -> datetime:
    """The slot of `week`, timezone-aware in `timezone`.

    A wall-clock time that does not exist on the day (skipped by the spring DST switch) is taken
    with the offset before the switch, i.e. it falls one hour later; one that exists twice (the
    autumn switch) is its first occurrence.
    """
    day = date.fromisocalendar(week.year, week.week, schedule.weekday)
    return datetime.combine(day, schedule.at, tzinfo=timezone)


def latest_slot(schedule: ScheduleConfig, timezone: ZoneInfo, now: datetime) -> datetime:
    """The latest slot at or before `now`."""
    week = IsoWeek.of(now, timezone)
    slot = slot_of(schedule, timezone, week)
    if to_utc(slot) > to_utc(now):
        slot = _shift(schedule, timezone, slot, -1)
    return slot


def next_slot(schedule: ScheduleConfig, timezone: ZoneInfo, now: datetime) -> datetime:
    """The first slot after `now`."""
    return _shift(schedule, timezone, latest_slot(schedule, timezone, now), 1)


def week_of_slot(slot: datetime) -> IsoWeek:
    """The ISO week a slot belongs to (on its own wall clock)."""
    iso = slot.isocalendar()
    return IsoWeek(iso.year, iso.week)


def due(config: Config, checks: WeeklyChecks, now: datetime) -> Decision:
    """Whether the weekly check is due at `now`; see the module docstring."""
    schedule, timezone = config.schedule, config.timezone
    now = to_utc(now)
    slot = latest_slot(schedule, timezone, now)
    week = week_of_slot(slot)
    end = to_utc(slot) + schedule.catch_up
    following = to_utc(_shift(schedule, timezone, slot, 1))
    check = checks.weekly_check(week)

    def decision(action: Action, until: datetime, reason: str) -> Decision:
        return Decision(action, week, slot, until, reason)

    if check is not None and check.completed_at is not None:
        return decision(Action.WAIT, following, f"the check for {week} has completed")
    if now >= end:
        first_run = checks.first_run()
        if first_run is None or to_utc(first_run) >= end:
            return decision(
                Action.WAIT, following, f"the window for {week} ended before the first run"
            )
        if check is not None and check.missed_reported_at is not None:
            return decision(Action.WAIT, following, f"the check for {week} was missed")
        return decision(Action.MISSED, end, f"the catch-up window for {week} has ended")
    if check is not None and check.last_attempt_at is not None:
        retry_at = to_utc(check.last_attempt_at) + schedule.retry_interval
        if now < retry_at:
            return decision(
                Action.WAIT, min(retry_at, end), f"the check for {week} failed; retrying later"
            )
    return decision(Action.RUN, end, f"the check for {week} is due")


def _shift(schedule: ScheduleConfig, timezone: ZoneInfo, slot: datetime, weeks: int) -> datetime:
    """The slot `weeks` weeks after `slot`, on the wall clock (not 168 hours: DST)."""
    day = slot.date() + weeks * WEEK
    return datetime.combine(day, schedule.at, tzinfo=timezone)


__all__ = [
    "Action",
    "Decision",
    "WeeklyChecks",
    "due",
    "latest_slot",
    "next_slot",
    "slot_of",
    "week_of_slot",
]
