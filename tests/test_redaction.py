"""Redacting secrets from text and from the log (no network, no real handlers)."""

import io
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from kita_service.cli import main
from kita_service.redaction import MASK, RedactingFilter, install_log_redaction, redact

TOKEN = "123456:SECRET-token_value"
SECRETS = (
    TOKEN,
    "user:pass@",
    "abcdefgh12345678xyz",
    "r3fr3sh-T0ken-value",
)
FORMAT = "%(levelname)s %(name)s: %(message)s"


@pytest.fixture
def log() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    """A logger of its own with one stream handler that has the redacting filter."""
    logger = logging.getLogger("test_redaction")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(FORMAT))
    logger.addHandler(handler)
    install_log_redaction((TOKEN,), logger)
    yield logger, stream
    logger.removeHandler(handler)


def _fetch() -> None:
    raise OSError(
        "rclone: Failed to copy: https://user:pass@example.com/x: "
        'oauth2: {"refresh_token": "r3fr3sh-T0ken-value"}'
    )


def _send() -> None:
    try:
        _fetch()
    except OSError as e:
        raise RuntimeError(
            f"POST https://api.telegram.org/bot{TOKEN}/sendPhoto: "
            "Authorization: Bearer abcdefgh12345678xyz"
        ) from e


def test_exception_and_traceback_are_redacted(log: tuple[logging.Logger, io.StringIO]) -> None:
    logger, stream = log
    try:
        _send()
    except RuntimeError as e:
        logger.exception("send failed: %s (token %s)", e, TOKEN)
    text = stream.getvalue()
    assert "Traceback (most recent call last)" in text
    assert "The above exception was the direct cause" in text
    for secret in SECRETS:
        assert secret not in text
    assert MASK in text
    assert "https://***@example.com/x" in text
    assert "Bearer ***" in text
    assert '"refresh_token": "***"' in text
    assert f"bot{MASK}/sendPhoto" in text


def test_ordinary_log_lines_are_unchanged(log: tuple[logging.Logger, io.StringIO]) -> None:
    logger, stream = log
    sha = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    lines = [
        ("post %s of %s (sha256 %s) completed", (3, "Wochenplan_KW51_final_2026.pdf", sha)),
        ("weekly check on %s at %s (%s), catch-up %s", ("Monday", "18:00", "Europe/Berlin", "2d")),
        ("fetch: /data/work/pages/page-01.jpg  and   two spaces\n  kept, " + "x" * 400, ()),
        ("chat 42 is not allowed: message ignored", ()),
    ]
    plain = logging.Formatter(FORMAT)
    expected = []
    for msg, args in lines:
        record = logger.makeRecord(logger.name, logging.INFO, __file__, 1, msg, args, None)
        expected.append(plain.format(record))
        logger.info(msg, *args)
    assert stream.getvalue() == "".join(f"{line}\n" for line in expected)


def test_a_record_is_redacted_once_for_all_handlers() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "token %s", (TOKEN,), None)
    first, second = RedactingFilter((TOKEN,)), RedactingFilter(())
    assert first.filter(record)
    assert second.filter(record)
    assert record.getMessage() == f"token {MASK}"


def test_redact_keeps_the_shape() -> None:
    text = "line one\n  password = hunter2\n\tline three"
    assert redact(text) == f"line one\n  password = {MASK}\n\tline three"
    assert redact("secret xyz here", ["xyz", ""]) == f"secret {MASK} here"


def test_cli_logs_are_redacted_for_every_logger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI's logging setup installs the filter on the root handlers: third-party loggers
    that propagate there are redacted too, and the token is known before it is validated."""
    monkeypatch.chdir(tmp_path)
    environ = {"TELEGRAM_BOT_TOKEN": TOKEN, "KITA_CONFIG": str(tmp_path / "missing.toml")}
    main(["check-config"], environ)
    root = logging.getLogger()
    try:
        assert root.handlers
        assert all(any(isinstance(f, RedactingFilter) for f in h.filters) for h in root.handlers)
        logging.getLogger("httpx").warning("GET https://api.telegram.org/bot%s/getMe", TOKEN)
        logging.getLogger("rclone").error("token = abc123secret")
        out = capsys.readouterr().out
        assert TOKEN not in out
        assert "abc123secret" not in out
        assert f"bot{MASK}/getMe" in out
        assert f"token = {MASK}" in out
    finally:
        for handler in root.handlers[:]:
            if any(isinstance(f, RedactingFilter) for f in handler.filters):
                root.removeHandler(handler)
