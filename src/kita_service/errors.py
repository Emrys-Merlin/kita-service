"""Exceptions shared by several modules, and the steps a failure is reported under.

Kept free of kita_service imports, so every module can use it.
"""

from collections.abc import Generator
from contextlib import contextmanager
from enum import StrEnum


class ConfigError(ValueError):
    """The config file or the environment is invalid."""


class FailedStep(StrEnum):
    """The step of a run a failure is reported under (the `step` of the error message).

    Adding a step is adding a member here (and a row in `docs/how-to/operate/troubleshoot.md`).
    """

    UPLOAD = "upload"
    """Ingesting a PDF: reading it, choosing its name in the base folder, uploading it."""
    FETCH = "fetch"
    """Listing the remote folder, fetching and hashing a file, looking it up in the state."""
    RENDER = "render"
    """Rendering the PDF's pages to images."""
    STAMP = "stamp"
    """Drawing the stamp onto the page images."""
    MESSAGE = "message"
    """Rendering the post's message from its template."""
    SEND = "send"
    """Checking the post against Telegram's limits, sending it and recording it."""
    SCHEDULE = "schedule"
    """The weekly check did not complete before its catch-up window ended (reported once)."""


class StepFailed(Exception):
    """A step of a run failed. `cause` is the original exception; the message is its message."""

    def __init__(self, step: FailedStep, cause: Exception) -> None:
        self.step = step
        self.cause = cause
        super().__init__(str(cause) or type(cause).__name__)


@contextmanager
def failing_step(step: FailedStep) -> Generator[None]:
    """Any exception raised inside becomes `StepFailed(step, …)`, unless it already is one: the
    innermost step names the failure."""
    try:
        yield
    except StepFailed:
        raise
    except Exception as e:
        raise StepFailed(step, e) from e


__all__ = ["ConfigError", "FailedStep", "StepFailed", "failing_step"]
