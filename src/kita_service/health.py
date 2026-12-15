"""Whether the service can do its job, for monitors to ask: the state behind `GET /health`.

The reconcile loop records what it sees in a `HealthState`; `check` turns it into the answer, as
a pure function of (state, now). Answering never calls Telegram, rclone or the state database,
so polling adds no load and no new way to fail.

The service is **down** while

- **starting**: the loop has not started its first tick yet;
- **stale loop**: no tick has finished for more than `STALE_TICKS` × the tick interval, and no
  tick is in progress for less than `BUSY_LIMIT` (a check that posts several files may take a
  while);
- **stale poller** (while the bot is on): no `getUpdates` request has succeeded for more than
  `STALE_POLLS` × the poll timeout (at least `POLL_MIN_LIMIT`), and the bot is not handling
  updates for less than `BUSY_LIMIT`. A broken bot token makes every poll fail, so an image
  that cannot read the chat is rolled back.

A weekly check that failed or was missed, a poll that failed only briefly, and a failed
`/ingest` are only **warnings** or not reported at all: an rclone or Telegram hiccup must
not make `podman auto-update` roll back a working image. The answer holds no personal data: ISO
weeks, moments, step names and counts only — no file names, no error texts.
"""

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import kita_service
from kita_service.clock import Clock, IsoWeek, to_utc

logger = logging.getLogger(__name__)

# The loop is stale after this many tick intervals without a finished tick.
STALE_TICKS = 3
# A tick in progress counts as alive for this long (or STALE_TICKS ticks, if that is longer).
BUSY_LIMIT = timedelta(minutes=30)
PATH = "/health"
# A request that is not complete by then is dropped.
REQUEST_TIMEOUT = timedelta(seconds=5)
STARTING = "starting"
# The poller is stale after this many poll timeouts without a successful poll …
STALE_POLLS = 3
# … but never sooner than this.
POLL_MIN_LIMIT = timedelta(minutes=1)


@dataclass(frozen=True)
class CheckOutcome:
    """How the last weekly check (or its catch-up window) ended."""

    week: IsoWeek
    at: datetime
    outcome: str
    """`completed`, `failed` or `missed`."""
    posted: int | None = None
    """Files posted by a completed check."""
    step: str | None = None
    """The step a failed check failed in."""

    def body(self) -> dict[str, object]:
        return {
            "week": str(self.week),
            "outcome": self.outcome,
            "at": _iso(self.at),
            "posted": self.posted,
            "step": self.step,
        }

    @property
    def warning(self) -> str | None:
        if self.outcome == "failed":
            return f"weekly check for {self.week} failed in step {self.step}; retrying"
        if self.outcome == "missed":
            return f"weekly check for {self.week} missed: its catch-up window ended"
        return None


@dataclass
class HealthState:
    """What the loop has seen, as `check` needs it. Every method is told the time."""

    tick_interval: timedelta = timedelta(seconds=60)
    started: datetime | None = None
    last_tick: datetime | None = None
    """The end of the last tick that did not raise."""
    tick_started: datetime | None = None
    """A tick in progress."""
    last_check: CheckOutcome | None = None
    warnings: list[str] = field(default_factory=list)
    poll_timeout: timedelta | None = None
    """The bot's long-poll timeout; None while the bot is off (then the poller is not checked)."""
    last_poll: datetime | None = None
    """The end of the last successful `getUpdates` request."""
    poll_failing_since: datetime | None = None
    """The first of the polls that failed since the last successful one."""
    handling_since: datetime | None = None
    """The bot is handling updates (an `/ingest`) since then."""

    def start(self, now: datetime) -> None:
        self.started = now
        self.last_tick = self.tick_started = None
        self.last_poll = self.poll_failing_since = self.handling_since = None

    def start_tick(self, now: datetime) -> None:
        self.tick_started = now

    def end_tick(self, now: datetime, *, ok: bool) -> None:
        """A tick ended; `ok` False if it raised (then it does not count as finished)."""
        self.tick_started = None
        if ok:
            self.last_tick = now

    def record_check(self, outcome: CheckOutcome) -> None:
        self.last_check = outcome

    def record_poll(self, now: datetime, *, ok: bool) -> None:
        """A `getUpdates` request ended; `ok` False if it failed."""
        if ok:
            self.last_poll = now
            self.poll_failing_since = None
        elif self.poll_failing_since is None:
            self.poll_failing_since = now

    def start_handling(self, now: datetime) -> None:
        self.handling_since = now

    def end_handling(self) -> None:
        self.handling_since = None


@dataclass(frozen=True)
class Health:
    """The answer of `GET /health`."""

    reasons: list[str]
    warnings: list[str]
    last_tick: datetime | None = None
    last_check: CheckOutcome | None = None
    last_poll: datetime | None = None

    @property
    def up(self) -> bool:
        return not self.reasons

    @property
    def status_code(self) -> int:
        return 200 if self.up else 503

    def body(self) -> dict[str, object]:
        return {
            "status": "up" if self.up else "down",
            "version": kita_service.__version__,
            "last_tick": _iso(self.last_tick),
            "last_check": None if self.last_check is None else self.last_check.body(),
            "last_poll": _iso(self.last_poll),
            "reasons": self.reasons,
            "warnings": self.warnings,
        }


def check(state: HealthState, now: datetime) -> Health:
    """Whether the service is up at `now`, and if not, why."""
    warnings = list(state.warnings)
    if state.last_check is not None and (warning := state.last_check.warning) is not None:
        warnings.append(warning)
    reasons: list[str] = []
    limit = STALE_TICKS * state.tick_interval
    if state.started is None:
        reasons.append(STARTING)
    elif _busy(state, now, limit):
        pass
    elif state.last_tick is None:
        if now - state.started > limit:
            reasons.append(f"no tick finished since the start {_ago(state.started, now)}")
        else:
            reasons.append(STARTING)
    elif now - state.last_tick > limit:
        reasons.append(f"last tick finished {_ago(state.last_tick, now)}")
    _check_poller(state, now, reasons, warnings)
    return Health(reasons, warnings, state.last_tick, state.last_check, state.last_poll)


def _check_poller(
    state: HealthState, now: datetime, reasons: list[str], warnings: list[str]
) -> None:
    """Add the poller's reason to be down, or its warning; nothing while the bot is off."""
    if state.poll_timeout is None or state.started is None:
        return
    limit = max(STALE_POLLS * state.poll_timeout, POLL_MIN_LIMIT)
    handling = state.handling_since
    if handling is not None and now - handling <= BUSY_LIMIT:
        return
    last = state.last_poll
    if last is None and now - state.started > limit:
        reasons.append(f"no successful Telegram poll since the start {_ago(state.started, now)}")
    elif last is not None and now - last > limit:
        reasons.append(f"last successful Telegram poll {_ago(last, now)}")
    elif state.poll_failing_since is not None:
        warnings.append(
            f"polling Telegram fails since {_ago(state.poll_failing_since, now)}; retrying"
        )


# --- HTTP ---------------------------------------------------------------------------------------

_REASONS = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    503: "Service Unavailable",
}


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, object]
    headers: tuple[tuple[str, str], ...] = ()

    def encode(self) -> bytes:
        content = json.dumps(self.body).encode()
        head = [
            f"HTTP/1.1 {self.status} {_REASONS[self.status]}",
            "Content-Type: application/json",
            f"Content-Length: {len(content)}",
            "Connection: close",
            *(f"{name}: {value}" for name, value in self.headers),
        ]
        return "\r\n".join(head).encode() + b"\r\n\r\n" + content


def respond(request: bytes, state: HealthState, now: datetime) -> Response:
    """The response to an HTTP request (its head: request line and headers).

    `GET /health` (any query string) answers with `check`; another path is 404, another method
    on it 405.
    """
    parts = request.split(b"\r\n", 1)[0].decode("latin-1").split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/"):
        return Response(400, {"error": "bad request"})
    method, target = parts[0], parts[1]
    if target.split("?", 1)[0] != PATH:
        return Response(404, {"error": "not found"})
    if method != "GET":
        return Response(405, {"error": "method not allowed"}, (("Allow", "GET"),))
    health = check(state, now)
    return Response(health.status_code, health.body())


async def start_server(
    state: HealthState, clock: Clock, port: int, host: str | None = None
) -> asyncio.Server:
    """Serve `GET /health` at `port` (all interfaces, or `host`), until the server is closed."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT.total_seconds()):
                request = await reader.readuntil(b"\r\n\r\n")
                writer.write(respond(request, state, clock.now()).encode())
                await writer.drain()
        except TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError:
            logger.debug("dropped an incomplete health request")
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(handle, host=host, port=port)
    logger.info("health endpoint on port %d, path %s", port, PATH)
    return server


def _busy(state: HealthState, now: datetime, limit: timedelta) -> bool:
    """A tick is in progress, and not for longer than it may take."""
    started = state.tick_started
    return started is not None and now - started <= max(limit, BUSY_LIMIT)


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else to_utc(moment).isoformat()


def _ago(moment: datetime, now: datetime) -> str:
    minutes = int((now - moment).total_seconds() // 60)
    return f"{minutes} min ago"


__all__ = [
    "BUSY_LIMIT",
    "PATH",
    "POLL_MIN_LIMIT",
    "STALE_POLLS",
    "STALE_TICKS",
    "STARTING",
    "CheckOutcome",
    "Health",
    "HealthState",
    "Response",
    "check",
    "respond",
    "start_server",
]
