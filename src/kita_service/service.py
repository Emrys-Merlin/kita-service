"""The long-running service: a reconcile loop over (config, state, now), plus the health endpoint.

Every `[schedule] tick` the loop runs its **tick jobs** in order. The first is the weekly check
(`Service.weekly_check`): it asks `kita_service.schedule.due` what to do and does it. Later work
that has to be looked at on every tick (and after a restart) is another job: an async callable
that gets the tick's time, appended to `Service.jobs`. A job that raises is logged; the tick then
does not count as finished for the health endpoint, and the loop goes on.

Next to the loop, `Service.run` hosts long-running **tasks** (e.g. a Telegram poller): async
callables that get the stop event and run until it is set. A task that ends or fails while the
service is not stopping stops the service with an error.

With questions for a note on (`Service.ask_for_notes`, called by the bot when
`[bot] ask_for_note` is on), the weekly check and `check_now` ask about each new file instead of
posting it (`kita_service.notes`), and a tick job looks after the open questions: reminders,
timeouts, retries.

The pipeline is synchronous. It runs in a worker thread, under `Service.lock`, one at a time:
`await service.locked(fn, *args)` is the way for every caller (the weekly check, a bot command)
to use the pipeline, the store or the Telegram client, so the event loop — and the health
endpoint — stay responsive while a check renders and sends.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kita_service.clock import Clock, IsoWeek
from kita_service.config import Config
from kita_service.errors import FailedStep, StepFailed
from kita_service.health import CheckOutcome, HealthState, start_server
from kita_service.notes import Notes
from kita_service.notify import (
    Notifier,
    notify_error,
    notify_nothing_new_if_due,
    report_failure,
    run_succeeded,
)
from kita_service.pipeline import CheckResult, Pipeline, check
from kita_service.schedule import Action, Decision, due
from kita_service.source import Source
from kita_service.store import Store

logger = logging.getLogger(__name__)

# How long `run` waits for its tasks to end after the stop, before it cancels them.
TASK_GRACE = timedelta(seconds=10)

TickJob = Callable[[datetime], Awaitable[None]]
"""Work done on every tick: gets the tick's time (`clock.now()` when the tick started)."""
Task = Callable[[asyncio.Event], Coroutine[Any, Any, None]]
"""A long-running task next to the loop: gets the stop event and returns once it is set."""


@dataclass
class Service:
    """What the loop needs. `jobs` starts with the weekly check."""

    config: Config
    store: Store
    pipeline: Pipeline
    notifier: Notifier
    source: Source
    work: Path
    """Where fetched files go."""
    out: Path
    """Where the pages are rendered (one folder per file)."""
    clock: Clock
    health: HealthState = field(default_factory=HealthState)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    jobs: list[TickJob] = field(default_factory=list)
    notes: Notes | None = None
    """Set by `ask_for_notes`: the folder check asks for a note instead of posting."""

    def __post_init__(self) -> None:
        self.health.tick_interval = self.config.schedule.tick
        self.jobs.insert(0, self.weekly_check)

    def ask_for_notes(self) -> Notes:
        """From now on the folder check asks for a note before it posts a new file, and every
        tick looks after the open questions. Only for a service whose bot reads the answers."""
        if self.notes is None:
            self.notes = Notes(self.pipeline, self.notifier, self.work, self.out)
            self.jobs.append(self.note_questions)
        return self.notes

    async def note_questions(self, now: datetime) -> None:
        """The tick job of the questions for a note: remind, time out, retry, under the lock."""
        if self.notes is not None:
            await self.locked(self.notes.reconcile)

    def _check(self) -> CheckResult:
        """The folder check: asking for a note if that is on, else posting right away."""
        if self.notes is not None:
            return self.notes.check(self.source)
        return check(self.pipeline, self.source, self.work, self.out)

    async def locked[**P, T](self, fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run `fn` in a worker thread while holding `lock`."""
        async with self.lock:
            return await asyncio.to_thread(fn, *args, **kwargs)

    async def run(
        self, stop: asyncio.Event, tasks: Sequence[Task] = (), health_port: int = 0
    ) -> None:
        """Tick until `stop` is set, with `tasks` running next to the loop.

        The first tick runs at once; a tick in progress is finished before returning, and the
        tasks get `TASK_GRACE` to end on their own before they are cancelled. With a
        `health_port`, `GET /health` is served on it while the loop runs.
        """
        server = await _start_health_server(self.health, self.clock, health_port)
        self.health.start(self.clock.now())
        # Once per database: slots whose window ended before this are not reported as missed.
        await self.locked(self.store.record_first_run, self.clock.now())
        stopped = asyncio.create_task(stop.wait())
        running = [asyncio.create_task(task(stop)) for task in tasks]
        try:
            while True:
                await self.tick()
                sleep = asyncio.create_task(self.clock.sleep(self.config.schedule.tick))
                done, _ = await asyncio.wait(
                    {stopped, sleep, *running}, return_when=asyncio.FIRST_COMPLETED
                )
                sleep.cancel()
                if stopped in done:
                    logger.info("shutting down")
                    return
                for task in running:
                    if task in done:
                        task.result()  # re-raises a failure
                        raise RuntimeError("a service task ended unexpectedly")
        finally:
            if running and stop.is_set():
                # Tasks end on their own once they see the stop; give them a moment to.
                await asyncio.wait(running, timeout=TASK_GRACE.total_seconds())
            for task in (stopped, *running):
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if server is not None:
                server.close()
                await server.wait_closed()

    async def tick(self) -> None:
        """Run every tick job once; a job that raises is logged, and the next one runs."""
        now = self.clock.now()
        self.health.start_tick(now)
        ok = True
        for job in self.jobs:
            try:
                await job(now)
            except Exception:
                logger.exception("tick job %s failed; trying again next tick", _name(job))
                ok = False
        self.health.end_tick(self.clock.now(), ok=ok)

    async def weekly_check(self, now: datetime) -> None:
        """The tick job of the weekly check: decide (`due`) and act, under the lock."""
        await self.locked(self.reconcile_weekly_check)

    def reconcile_weekly_check(self) -> Decision:
        """Decide whether the weekly check is due now, and run or report it. Synchronous."""
        now = self.clock.now()
        decision = due(self.config, self.store, now)
        logger.debug("weekly check: %s (until %s)", decision.reason, decision.until)
        match decision.action:
            case Action.RUN:
                self._run_weekly_check(decision.week)
            case Action.MISSED:
                self._report_missed(decision, now)
            case Action.WAIT:
                pass
        return decision

    def _run_weekly_check(self, week: IsoWeek) -> None:
        logger.info("weekly check for %s starts", week)
        self.store.record_check_attempt(week, self.clock.now())
        try:
            result = self._check()
        except StepFailed as failure:
            report_failure(self.notifier, failure)
            self.health.record_check(
                CheckOutcome(week, self.clock.now(), "failed", step=str(failure.step))
            )
            logger.info(
                "weekly check for %s failed; retrying in %s",
                week,
                self.config.schedule.retry_interval,
            )
            return
        posted, asked = len(result.posted), len(result.asked)
        now = self.clock.now()
        # Complete once every new file is posted or asked about; the posts follow the answers.
        self.store.record_check_completed(week, now, posted)
        logger.info(
            "weekly check for %s completed: %d file(s) posted, %d asked about",
            week,
            posted,
            asked,
        )
        self.health.record_check(CheckOutcome(week, now, "completed", posted=posted))
        # A file asked about is new: no "nothing new" notice, also while a question from an
        # earlier `/check` is still waiting for its answer.
        waiting = self.notes is not None and bool(self.store.open_pending_notes())
        notify_nothing_new_if_due(self.notifier, week, posted=posted + asked + int(waiting))
        run_succeeded(self.notifier)

    def check_now(self, *, reply_to: int | None = None) -> CheckResult:
        """The folder check outside the schedule (the bot's `/check`). Synchronous.

        The same `check` as the weekly one, but it is not the week's check: nothing is recorded
        in `weekly_checks` and no "nothing new" notice is sent. A failure is reported with
        `report_failure` — as an answer to `reply_to`, if given — and raised again as
        `StepFailed`; a success clears the open error messages.
        """
        logger.info("folder check on request starts")
        try:
            result = self._check()
        except StepFailed as failure:
            report_failure(self.notifier, failure, reply_to=reply_to)
            raise
        logger.info(
            "folder check on request completed: %d file(s) posted, %d asked about",
            len(result.posted),
            len(result.asked),
        )
        run_succeeded(self.notifier)
        return result

    def _report_missed(self, decision: Decision, now: datetime) -> None:
        end = decision.until.astimezone(self.config.timezone)
        error = (
            f"the weekly check for {decision.week} did not complete before its catch-up window "
            f"ended ({end:%Y-%m-%d %H:%M %Z}); new files are picked up by the next week's check"
        )
        logger.error("%s", error)
        notify_error(self.notifier, FailedStep.SCHEDULE, error)
        self.store.record_missed_reported(decision.week, now)
        self.health.record_check(CheckOutcome(decision.week, now, "missed"))


async def _start_health_server(
    health: HealthState, clock: Clock, port: int
) -> asyncio.Server | None:
    """Serve `GET /health` on `port`, if not 0. A port in use is logged; the service runs anyway."""
    if not port:
        return None
    try:
        return await start_server(health, clock, port)
    except OSError as e:
        # An expected setup error that the message fully explains; a traceback adds nothing.
        logger.error("cannot serve the health endpoint on port %d: %s", port, e)  # noqa: TRY400
        return None


def _name(job: TickJob) -> str:
    return getattr(job, "__name__", repr(job))


__all__ = ["Service", "Task", "TickJob"]
