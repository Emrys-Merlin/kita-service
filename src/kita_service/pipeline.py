"""The folder check and the post of one file, with the state database.

The check comes in two parts that can be called separately:

1. `find_new_files`: list the base folder, select the candidates, drop the ones seen before,
   fetch and hash the rest, and skip (and record as seen) those whose SHA-256 was already posted.
2. `post_file`: render, stamp, write the message and send one file as one post, recording every
   sent step right after Telegram confirmed it. A post that stopped halfway is resumed: only the
   steps not recorded yet are sent. It works on its own for a file found earlier.

`check` calls (1) and then (2) for each new file, oldest first, with an empty note, and records
each file as seen. `once`, the schedule and the bot's commands all go through these functions.
Without a Telegram client (`Pipeline.client is None`) every step runs but nothing is sent or
recorded: the dry run.

A failure leaves these functions as `StepFailed`, naming the step (`fetch`, `render`, `stamp`,
`message`, `send`) with the original exception as its `cause`; `kita_service.notify` reports it.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from kita_service.clock import Clock, IsoWeek
from kita_service.config import Config, PdfTooLarge
from kita_service.errors import FailedStep, failing_step
from kita_service.message import MESSAGE_FILE, render_message
from kita_service.post import (
    DOCUMENT_MAX_BYTES,
    Kind,
    Step,
    check_post,
    describe_plan,
    format_size,
    plan_post,
    send_step,
    skip_large_document,
    step_keys,
)
from kita_service.render import PageRenderer, clear_pages
from kita_service.source import (
    RemoteFile,
    Source,
    SourceMissing,
    select_candidates,
    sha256_file,
)
from kita_service.stamp import stamp_pages
from kita_service.store import Post, PostSource, SeenOutcome, Store
from kita_service.telegram import TelegramClient
from kita_service.templates import check_text, template_values, time_values

PLAN_FILE = "plan.txt"

logger = logging.getLogger(__name__)

Echo = Callable[[str], None]


@dataclass(frozen=True)
class Pipeline:
    """What the check and a post need. `client` None: dry run, nothing is sent or recorded."""

    config: Config
    store: Store
    renderer: PageRenderer
    clock: Clock
    client: TelegramClient | None = None
    chat_id: str = ""
    echo: Echo = print

    @property
    def dry_run(self) -> bool:
        return self.client is None

    @property
    def prefix(self) -> str:
        return "Dry run: " if self.dry_run else ""

    def when(self, moment: datetime) -> str:
        """`moment` for people: `YYYY-MM-DD HH:MM TZ` in the config timezone."""
        return f"{moment.astimezone(self.config.timezone):%Y-%m-%d %H:%M %Z}"


@dataclass(frozen=True)
class FoundFile:
    """A PDF to post: its local copy and SHA-256, and the remote file it came from, if any."""

    local: Path
    sha256: str
    remote: RemoteFile | None = None

    @property
    def name(self) -> str:
        """The remote path, or the local path for a local file."""
        return self.remote.path if self.remote else str(self.local)


@dataclass(frozen=True)
class PostResult:
    """What `post_file` did with a file.

    `sent`: the post was sent now (or, in a dry run, would be); False if a completed post with
    the file's SHA-256 already existed, which is then `post`. `messages`: messages sent now.
    """

    file: FoundFile
    post: Post | None
    sent: bool
    messages: int = 0


@dataclass(frozen=True)
class Found:
    """The result of `find_new_files`. Each list is oldest first."""

    new: list[FoundFile] = field(default_factory=list)
    """Fetched, not posted yet: to be posted."""
    seen: list[RemoteFile] = field(default_factory=list)
    """Seen by an earlier check: not fetched again."""
    already_sent: list[PostResult] = field(default_factory=list)
    """Fetched, but a completed post with the same SHA-256 exists; recorded as seen."""


@dataclass(frozen=True)
class CheckResult:
    """The result of `check`: files posted, files skipped (already sent) and files seen before;
    with a question for a note (`kita_service.notes`), the new files asked about instead of
    posted."""

    posted: list[PostResult]
    skipped: list[PostResult]
    seen: list[RemoteFile]
    asked: list[FoundFile] = field(default_factory=list)


@failing_step(FailedStep.FETCH)
def find_new_files(p: Pipeline, source: Source, work: Path, *, force: bool = False) -> Found:
    """Part 1 of the check: the candidates that are new, fetched into `work` and hashed.

    No candidate at all is not an error. A candidate seen before is dropped without fetching; a
    fetched one whose SHA-256 has a completed post is recorded as seen (`skipped`). With `force`
    every candidate is fetched and returned as new. A failure is `StepFailed` (`fetch`).
    """
    config = p.config
    now = p.clock.now()
    try:
        candidates = select_candidates(
            source.list(), now, config.source.pattern, config.source.max_age_days
        )
    except SourceMissing:
        candidates = []
    p.echo(f"{p.prefix}{len(candidates)} file(s) on the remote")
    found = Found()
    skip = "would skip" if p.dry_run else "skipped"
    for remote_file in candidates:
        if not force and (seen := p.store.seen_file(remote_file)) is not None:
            p.echo(f"{p.prefix}{remote_file.path}: {skip}, seen on {p.when(seen.first_seen_at)}")
            found.seen.append(remote_file)
            continue
        local = source.copy(remote_file, work)
        sha256 = sha256_file(local)
        p.echo(f"Fetched {_describe(p, remote_file)}")
        p.echo(f"  sha256 {sha256}")
        file = FoundFile(local, sha256, remote_file)
        if not force and (post := p.store.completed_post(sha256)) is not None:
            _already_sent(p, file, post)
            if not p.dry_run:
                p.store.record_seen(remote_file, sha256, SeenOutcome.SKIPPED, now, post.id)
            found.already_sent.append(PostResult(file, post, sent=False))
            continue
        found.new.append(file)
    return found


@failing_step(FailedStep.SEND)
def post_file(
    p: Pipeline,
    file: FoundFile,
    out: Path,
    *,
    note: str = "",
    force: bool = False,
    source: PostSource = PostSource.CHECK,
) -> PostResult:
    """Part 2 of the check: post `file` (rendered into `out`) with `note` as one post.

    A completed post with its SHA-256 → nothing is sent (unless `force`). A started but not
    completed one → it is resumed: only the steps not recorded yet are sent, so the caption is
    never sent twice. Otherwise a new post is started (`forced` if `force`). Every step is
    recorded right after Telegram confirmed it. Does not record the seen file; `check` does.
    A failure is `StepFailed`: `render`, `message` or `stamp` from `prepare`, else `send`.
    """
    store = p.store
    completed = store.completed_post(file.sha256)
    if completed is not None and not force:
        _already_sent(p, file, completed)
        return PostResult(file, completed, sent=False)
    resume = store.incomplete_post(file.sha256)
    steps = prepare(p, file.local, out, note=note)
    keys = step_keys(steps)
    done = store.sent_steps(resume.id) if resume else {}
    todo = [(key, step) for key, step in zip(keys, steps, strict=True) if key not in done]
    if resume is not None:
        verb = "would resume" if p.dry_run else "resuming"
        p.echo(
            f"{p.prefix}{file.name}: {verb} the post started on {p.when(resume.started_at)}, "
            f"{len(keys) - len(todo)} of {len(keys)} step(s) already sent"
        )
    if p.client is None:
        _write_plan(p, out, steps)
        again = " again" if completed is not None else ""
        p.echo(f"Dry run: {file.name}: would post{again}")
        return PostResult(file, resume, sent=True)
    check_post([step for _, step in todo])
    now = p.clock.now()
    post = resume or store.start_post(
        sha256=file.sha256,
        file_name=file.local.name,
        source=source,
        week=IsoWeek.of(now, p.config.timezone),
        started_at=now,
        forced=force,
    )
    count = 0
    for key, step in todo:
        ids = send_step(p.client, p.chat_id, step)
        store.record_step(post.id, key, ids, p.clock.now())
        count += len(ids)
    post = store.complete_post(post.id, p.clock.now())
    p.echo(f"Sent {file.local.name}: {count} message(s)")
    logger.info("post %s of %s (sha256 %s) completed", post.id, file.name, file.sha256)
    return PostResult(file, post, sent=True, messages=count)


def check(
    p: Pipeline, source: Source, work: Path, out: Path, *, force: bool = False
) -> CheckResult:
    """The folder check: post every new file, oldest first, one post each.

    Files are fetched into `work` and rendered into `out/NAME/`. Each file is recorded as seen
    once its post is out (or found already sent). A failure stops the check and propagates: the
    files before it stay posted and recorded, the failed one stays unseen and is fetched again
    (and its post resumed) by the next check. `force` posts every candidate again.
    """
    found = find_new_files(p, source, work, force=force)
    posted: list[PostResult] = []
    skipped = list(found.already_sent)
    used: set[str] = set()
    for file in found.new:
        folder = out / _unique(file.local.stem, used)
        result = post_file(p, file, folder, force=force)
        if not p.dry_run and file.remote is not None:
            outcome = SeenOutcome.POSTED if result.sent else SeenOutcome.SKIPPED
            post_id = result.post.id if result.post else None
            with failing_step(FailedStep.SEND):
                p.store.record_seen(file.remote, file.sha256, outcome, p.clock.now(), post_id)
        (posted if result.sent else skipped).append(result)
    return CheckResult(posted, skipped, found.seen)


def prepare(p: Pipeline, pdf: Path, out: Path, *, note: str = "") -> list[Step]:
    """Render `pdf` into `out`, write its message, stamp the pages; the planned post.

    A failure is `StepFailed` with the step: `render`, `message` or `stamp`.
    """
    config = p.config
    with failing_step(FailedStep.RENDER):
        out.mkdir(parents=True, exist_ok=True)
        clear_pages(out)
        (out / MESSAGE_FILE).unlink(missing_ok=True)
        (out / PLAN_FILE).unlink(missing_ok=True)
        pages = p.renderer.render(pdf, out, config.render.dpi, config.render.jpeg_quality)
    p.echo(f"{p.prefix}{len(pages)} page(s) from {pdf} written to {out}/")
    for page in pages:
        p.echo(f"  {page}")
    now = p.clock.now()
    with failing_step(FailedStep.MESSAGE):
        message = render_message(config, now, file_name=pdf.stem, pages=len(pages), note=note)
        (out / MESSAGE_FILE).write_text(message + "\n", encoding="utf-8")
    echo_text(p.echo, f"Message ({out / MESSAGE_FILE})", message)
    if config.stamp.enabled:
        values = template_values(
            now, config.timezone, file_name=pdf.stem, pages=len(pages), note=note
        )
        with failing_step(FailedStep.STAMP):
            stamped = stamp_pages(
                pages,
                lambda page: config.stamp.text.render(values | {"page": page, "caption": message}),
                config.stamp.pages,
                config.stamp.style,
                config.render.jpeg_quality,
            )
        p.echo(f"{p.prefix}stamped {len(stamped)} page(s)")
    steps = plan_post(pages, pdf, message, config.telegram.send_pdf)
    if config.telegram.pdf_too_large is PdfTooLarge.SKIP:
        with failing_step(FailedStep.MESSAGE):
            steps = skip_large_document(steps, lambda path: _pdf_too_large_notice(p, path, now))
        for step in steps:
            if step.kind is Kind.PDF_TOO_LARGE:
                size = format_size(pdf.stat().st_size)
                limit = format_size(DOCUMENT_MAX_BYTES)
                logger.warning(
                    "%s is %s, over Telegram's %s limit for documents: posting without the PDF",
                    pdf.name,
                    size,
                    limit,
                )
                p.echo(f"{p.prefix}{pdf.name} is {size}, over the {limit} limit: post without it")
    return steps


def _pdf_too_large_notice(p: Pipeline, pdf: Path, now: datetime) -> str:
    """The text of `notices.pdf_too_large` for `pdf`; empty: no notice."""
    template = p.config.notices.pdf_too_large
    values = time_values(now, p.config.timezone) | {
        "file_name": pdf.stem,
        "size": format_size(pdf.stat().st_size),
        "limit": format_size(DOCUMENT_MAX_BYTES),
    }
    return check_text(template.render(values), template.where)


def echo_text(echo: Echo, label: str, text: str) -> None:
    """`label:` and then `text` indented by two spaces, line by line."""
    echo(f"{label}:")
    for line in text.splitlines() or ["(empty)"]:
        echo(f"  {line}" if line else "")


def _write_plan(p: Pipeline, out: Path, steps: Sequence[Step]) -> None:
    plan = describe_plan(steps)
    path = out / PLAN_FILE
    path.write_text(plan, encoding="utf-8")
    echo_text(p.echo, f"Dry run: plan ({path})", plan)


def _already_sent(p: Pipeline, file: FoundFile, post: Post) -> None:
    skip = "would skip" if p.dry_run else "skipped"
    assert post.completed_at is not None
    p.echo(f"{p.prefix}{file.name}: {skip}, already sent on {p.when(post.completed_at)}")


def _describe(p: Pipeline, remote_file: RemoteFile) -> str:
    modified = remote_file.mod_time.astimezone(p.config.timezone).strftime("%Y-%m-%d %H:%M %Z")
    return f"{remote_file.path} ({remote_file.size} bytes, modified {modified})"


def _unique(name: str, used: set[str]) -> str:
    """`name`, or `name-2`, `name-3`, … if an earlier file of this run already took it."""
    candidate, n = name, 1
    while candidate.casefold() in used:
        n += 1
        candidate = f"{name}-{n}"
    used.add(candidate.casefold())
    return candidate


__all__ = [
    "PLAN_FILE",
    "CheckResult",
    "Found",
    "FoundFile",
    "Pipeline",
    "PostResult",
    "check",
    "echo_text",
    "find_new_files",
    "post_file",
    "prepare",
]
