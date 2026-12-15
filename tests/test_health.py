"""The health state, its check, the HTTP answer, and `kita-service health`."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

import kita_service
from kita_service.cli import main
from kita_service.clock import FixedClock, IsoWeek
from kita_service.health import (
    BUSY_LIMIT,
    STARTING,
    CheckOutcome,
    HealthState,
    check,
    respond,
    start_server,
)

T0 = datetime(2026, 12, 13, 17, 0, tzinfo=UTC)
TICK = timedelta(seconds=60)
LIMIT = 3 * TICK
W50 = IsoWeek(2026, 50)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def running(*, ticked: bool = True) -> HealthState:
    """A loop started at T0; with `ticked`, its first tick ended at T0."""
    state = HealthState(tick_interval=TICK)
    state.start(T0)
    if ticked:
        state.start_tick(T0)
        state.end_tick(T0, ok=True)
    return state


# --- check --------------------------------------------------------------------------------------


def test_up_once_ticked() -> None:
    health = check(running(), at(1))
    assert health.up
    assert health.status_code == 200
    body = health.body()
    assert body["status"] == "up"
    assert body["version"] == kita_service.__version__
    assert body["last_tick"] == T0.isoformat()
    assert body["last_check"] is None
    assert body["reasons"] == body["warnings"] == []


def test_down_before_the_loop_starts() -> None:
    health = check(HealthState(), T0)
    assert health.status_code == 503
    assert health.body()["status"] == "down"
    assert health.reasons == [STARTING]


def test_starting_until_the_first_tick() -> None:
    state = running(ticked=False)
    assert check(state, at(10)).reasons == [STARTING]
    assert check(state, at(LIMIT.total_seconds() + 1)).reasons == [
        "no tick finished since the start 3 min ago"
    ]


def test_down_when_the_loop_is_stale() -> None:
    state = running()
    assert check(state, T0 + LIMIT).up
    health = check(state, T0 + LIMIT + timedelta(minutes=1))
    assert health.reasons == ["last tick finished 4 min ago"]


def test_a_long_tick_in_progress_is_alive() -> None:
    state = running()
    state.start_tick(at(60))  # a check that posts many files
    assert check(state, at(60) + BUSY_LIMIT).up
    assert not check(state, at(61) + BUSY_LIMIT).up


def test_a_tick_that_raised_does_not_count() -> None:
    state = running()
    state.start_tick(at(60))
    state.end_tick(at(61), ok=False)
    assert state.last_tick == T0
    assert not check(state, T0 + LIMIT + timedelta(seconds=1)).up


def test_failed_check_is_a_warning_not_down() -> None:
    state = running()
    state.record_check(CheckOutcome(W50, T0, "failed", step="fetch"))
    health = check(state, at(1))
    assert health.up
    assert health.warnings == ["weekly check for 2026-W50 failed in step fetch; retrying"]
    assert health.body()["last_check"] == {
        "week": "2026-W50",
        "outcome": "failed",
        "at": T0.isoformat(),
        "posted": None,
        "step": "fetch",
    }


def test_missed_check_is_a_warning() -> None:
    state = running()
    state.record_check(CheckOutcome(W50, T0, "missed"))
    health = check(state, at(1))
    assert health.up
    assert health.warnings == ["weekly check for 2026-W50 missed: its catch-up window ended"]


def test_completed_check_clears_the_warning() -> None:
    state = running()
    state.record_check(CheckOutcome(W50, T0, "failed", step="send"))
    state.record_check(CheckOutcome(W50, at(1800), "completed", posted=2))
    health = check(state, at(1801))
    assert health.warnings == []
    assert health.last_check is not None
    assert health.last_check.posted == 2


# --- the bot's poller ---------------------------------------------------------------------------

POLL = timedelta(seconds=50)


def polling() -> HealthState:
    """A running loop whose bot polled successfully at T0, and that keeps ticking."""
    state = running()
    state.tick_interval = timedelta(days=1)
    state.poll_timeout = POLL
    state.record_poll(T0, ok=True)
    return state


def test_poller_off_is_not_checked() -> None:
    state = running()
    state.tick_interval = timedelta(days=1)
    health = check(state, at(3600))
    assert health.up
    assert health.body()["last_poll"] is None


def test_poller_up_and_last_poll_in_the_body() -> None:
    health = check(polling(), at(149))
    assert health.up
    assert health.body()["last_poll"] == T0.isoformat()


def test_poller_down_after_three_poll_timeouts() -> None:
    state = polling()
    state.record_poll(at(60), ok=False)
    assert check(state, at(150)).warnings == ["polling Telegram fails since 1 min ago; retrying"]
    health = check(state, at(151))
    assert not health.up
    assert health.reasons == ["last successful Telegram poll 2 min ago"]
    assert health.warnings == []
    state.record_poll(at(200), ok=True)
    health = check(state, at(201))
    assert health.up
    assert health.warnings == []


def test_poller_never_polled() -> None:
    state = running()
    state.tick_interval = timedelta(days=1)
    state.poll_timeout = POLL
    assert check(state, at(150)).up
    assert check(state, at(151)).reasons == [
        "no successful Telegram poll since the start 2 min ago"
    ]


def test_poller_limit_is_at_least_a_minute() -> None:
    state = polling()
    state.poll_timeout = timedelta(seconds=1)
    assert check(state, at(60)).up
    assert not check(state, at(61)).up


def test_poller_handling_an_ingest_is_alive() -> None:
    state = polling()
    state.start_handling(at(10))
    assert check(state, at(10) + BUSY_LIMIT).up
    assert not check(state, at(11) + BUSY_LIMIT).up
    state.end_handling()
    assert not check(state, at(500)).up


def test_starting_resets_the_poller() -> None:
    state = polling()
    state.record_poll(at(1), ok=False)
    state.start(at(2))
    assert (state.last_poll, state.poll_failing_since, state.handling_since) == (None, None, None)
    assert state.poll_timeout == POLL


# --- HTTP ---------------------------------------------------------------------------------------


def test_respond_health() -> None:
    response = respond(b"GET /health?x=1 HTTP/1.1\r\nHost: x\r\n\r\n", running(), at(1))
    assert response.status == 200
    raw = response.encode()
    head, _, content = raw.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 OK\r\nContent-Type: application/json")
    assert json.loads(content)["status"] == "up"


def test_respond_down_is_503() -> None:
    response = respond(b"GET /health HTTP/1.1\r\n\r\n", HealthState(), T0)
    assert response.status == 503
    assert response.encode().startswith(b"HTTP/1.1 503 Service Unavailable")


@pytest.mark.parametrize(
    ("request_line", "status"),
    [
        (b"GET /other HTTP/1.1", 404),
        (b"POST /health HTTP/1.1", 405),
        (b"garbage", 400),
    ],
)
def test_respond_errors(request_line: bytes, status: int) -> None:
    assert respond(request_line + b"\r\n\r\n", running(), at(1)).status == status


def test_server_on_localhost() -> None:
    """The only test with a socket: a server on 127.0.0.1, on a free port."""
    state = running()
    clock = FixedClock(at(5))

    async def scenario() -> tuple[int, dict]:
        server = await start_server(state, clock, 0, host="127.0.0.1")
        port = server.sockets[0].getsockname()[1]
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.get(f"http://127.0.0.1:{port}/health")
        finally:
            server.close()
            await server.wait_closed()
        return response.status_code, response.json()

    status, body = asyncio.run(scenario())
    assert status == 200
    assert body["status"] == "up"


# --- kita-service health ------------------------------------------------------------------------

UP = {"status": "up", "version": "1.2.3", "reasons": [], "warnings": []}
DOWN = {"status": "down", "version": "1.2.3", "reasons": ["last tick finished 4 min ago"]}


def _health_answer(
    monkeypatch: pytest.MonkeyPatch, status: int, body: object, urls: list[str] | None = None
) -> None:
    def get(url: str, *, timeout: float, trust_env: bool) -> httpx.Response:
        assert trust_env is False
        if urls is not None:
            urls.append(url)
        return httpx.Response(status, json=body)

    monkeypatch.setattr(httpx, "get", get)


@pytest.fixture(autouse=True)
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_health_up(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    urls: list[str] = []
    warned = {**UP, "warnings": ["weekly check for 2026-W50 failed in step fetch; retrying"]}
    _health_answer(monkeypatch, 200, warned, urls)
    assert main(["health"], {}) == 0  # needs no config file and no other env var
    assert urls == ["http://localhost:8081/health"]
    out = capsys.readouterr().out
    assert "up (HTTP 200, version 1.2.3)" in out
    assert "  warning: weekly check for 2026-W50 failed in step fetch; retrying" in out


def test_health_down(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    urls: list[str] = []
    _health_answer(monkeypatch, 503, DOWN, urls)
    assert main(["health"], {"KITA_HEALTH_PORT": "9000"}) == 1
    assert urls == ["http://localhost:9000/health"]
    assert "  down: last tick finished 4 min ago" in capsys.readouterr().out


def test_health_unreachable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def get(url: str, *, timeout: float, trust_env: bool) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", get)
    assert main(["health"], {}) == 1
    assert "no answer from http://localhost:8081/health: ConnectError" in capsys.readouterr().err


def test_health_unexpected_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _health_answer(monkeypatch, 200, ["up"])
    assert main(["health"], {}) == 1


def test_health_off(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _health_answer(monkeypatch, 200, UP)
    assert main(["health"], {"KITA_HEALTH_PORT": "0"}) == 1
    assert "the health endpoint is off" in capsys.readouterr().err


def test_health_bad_port(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["health"], {"KITA_HEALTH_PORT": "http"}) == 2
    assert "KITA_HEALTH_PORT must be a port number" in capsys.readouterr().err
