"""Ingest a PDF the operator sent in: upload it to the base folder and post it right away.

`ingest` does the work on a local file: hash it, skip it if a completed post with its SHA-256
exists, upload it to the base folder under `[ingest] name` (with a counter on a name clash, never
overwriting), and post it with `post_file` as a post with `source = "ingest"`. The upload is
recorded, so a retry after a failed post resumes the post without uploading the file again —
as long as the recorded upload is still in the folder: if it was deleted or moved (or another
file took its name), the retry uploads the PDF again.
A failure leaves it as `StepFailed`: `upload` for everything before the post, else the step of
`post_file`.

`run_ingest` wraps it for callers that report to the chat (`kita-service ingest`, the bot's
`/ingest`): a failure is reported through `report_failure` (answering `reply_to`, if given) and
raised again; a success clears the open error messages.

The folder check later lists the uploaded file, finds its SHA-256 already posted and records it as
seen without posting it again.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from zoneinfo import ZoneInfo

from kita_service.errors import FailedStep, StepFailed, failing_step
from kita_service.notify import Notifier, report_failure, run_succeeded
from kita_service.pipeline import FoundFile, Pipeline, PostResult, post_file
from kita_service.source import Source, sha256_file
from kita_service.store import PostSource, Upload
from kita_service.templates import Template, check_file_name, ingest_name_values

MAX_COUNTER = 9999
"""A name clash adds `_2` … `_9999`; beyond that something is wrong with the folder listing."""


@dataclass(frozen=True)
class IngestResult:
    """What `ingest` did with a PDF.

    `target`: the path in the base folder the PDF was uploaded to (in a dry run: would be), or
    was uploaded to by an earlier attempt (`uploaded` False); None if it was already sent.
    `post`: the post; `post.sent` is False if a completed post with the PDF's SHA-256 existed
    (then nothing was uploaded either, and `post.post` is that earlier post).
    """

    target: str | None
    uploaded: bool
    post: PostResult

    @property
    def already_sent(self) -> bool:
        return not self.post.sent


def target_name(
    template: Template,
    file_name: str,
    now: datetime,
    timezone: ZoneInfo,
    exists: Callable[[str], bool],
) -> str:
    """The name the PDF `file_name` is uploaded under: `template` rendered for `now` (in
    `timezone`), with `_2`, `_3`, … before the extension while `exists(name)` is true.

    `TemplateRenderError` if the template fails or does not give a plain file name.
    """
    values = ingest_name_values(now, timezone, PurePosixPath(file_name).name)
    return free_name(check_file_name(template.render(values), template.where), exists)


def free_name(name: str, exists: Callable[[str], bool]) -> str:
    """`name` if `exists(name)` is false, else the first free `name` with `_2`, `_3`, … before
    the extension (in the same folder)."""
    if not exists(name):
        return name
    path = PurePosixPath(name)
    stem, suffix = (path.stem, path.suffix) if path.stem else (path.name, "")
    folder = "" if str(path.parent) == "." else f"{path.parent}/"
    for n in range(2, MAX_COUNTER + 1):
        candidate = f"{folder}{stem}_{n}{suffix}"
        if not exists(candidate):
            return candidate
    raise RuntimeError(f"no free name for {name}: {stem}_2{suffix} to _{MAX_COUNTER} all exist")


def still_uploaded(source: Source, upload: Upload, size: int) -> bool:
    """Whether the recorded `upload` is still in the folder: a file at its path (ignoring
    upper/lower case) with the PDF's `size`. False if it was deleted or moved, or if a folder or
    a file of another size took its name. `SourceError` if the remote cannot be asked."""
    if not source.exists(upload.path):
        return False
    path = PurePosixPath(upload.path)
    folder = "" if str(path.parent) == "." else str(path.parent)
    wanted = upload.path.strip("/").casefold()
    return any(
        f.path.strip("/").casefold() == wanted and f.size == size for f in source.list(folder)
    )


def ingest(
    p: Pipeline,
    source: Source,
    pdf: Path,
    out: Path,
    *,
    note: str = "",
    force: bool = False,
) -> IngestResult:
    """Upload the local `pdf` to the base folder and post it (rendered into `out`) with `note`.

    `pdf`'s own name is the original name of the `[ingest] name` template, so a caller that
    downloads the file stores it under the name it was sent with. A completed post with the
    PDF's SHA-256 → nothing is uploaded or sent (unless `force`). An upload recorded for it by
    an earlier attempt and still in the folder → not uploaded again (unless `force`), the post
    is resumed; gone from the folder → uploaded again, to the recorded name if it is free,
    else with a counter, and recorded as a new upload. In a dry run (`p.client is None`) the
    name is resolved against the current listing and the post is planned, but nothing is
    uploaded, sent or recorded.
    """
    store = p.store
    with failing_step(FailedStep.UPLOAD):
        sha256 = sha256_file(pdf)
        completed = store.completed_post(sha256)
    if completed is not None and not force:
        assert completed.completed_at is not None
        skip = "would skip" if p.dry_run else "skipped"
        p.echo(f"{p.prefix}{pdf}: {skip}, already sent on {p.when(completed.completed_at)}")
        file = FoundFile(pdf, sha256)
        return IngestResult(None, False, PostResult(file, completed, sent=False))
    with failing_step(FailedStep.UPLOAD):
        earlier = None if force else store.last_upload(sha256)
        if earlier is not None and still_uploaded(source, earlier, pdf.stat().st_size):
            target, uploaded = earlier.path, False
            verb = "would use" if p.dry_run else "using"
            p.echo(f"{p.prefix}{pdf}: {verb} the upload of {p.when(earlier.uploaded_at)}, {target}")
        else:
            if earlier is None:
                config = p.config
                now = p.clock.now()
                target = target_name(
                    config.ingest.name, pdf.name, now, config.timezone, source.exists
                )
                again = ""
            else:
                p.echo(
                    f"{p.prefix}{pdf}: the upload of {p.when(earlier.uploaded_at)}, "
                    f"{earlier.path}, is missing"
                )
                target = free_name(earlier.path, source.exists)
                again = " again"
            uploaded = True
            if p.dry_run:
                p.echo(f"Dry run: would upload {pdf}{again} as {target}")
            else:
                source.upload(pdf, target)
                store.record_upload(sha256, target, p.clock.now())
                p.echo(f"Uploaded {pdf}{again} as {target}")
    result = post_file(
        p, FoundFile(pdf, sha256), out, note=note, force=force, source=PostSource.INGEST
    )
    return IngestResult(target, uploaded, result)


def run_ingest(
    p: Pipeline,
    notifier: Notifier,
    source: Source,
    pdf: Path,
    out: Path,
    *,
    note: str = "",
    force: bool = False,
    reply_to: int | None = None,
) -> IngestResult:
    """`ingest`, reporting a failure to the chat and clearing open errors on success.

    A failure is reported with `report_failure` — as an answer to `reply_to` if given (the
    `/ingest` message), which is then sent even if the same error is open — and raised again as
    `StepFailed`. Synchronous: the service calls it through `Service.locked`.
    """
    try:
        result = ingest(p, source, pdf, out, note=note, force=force)
    except StepFailed as failure:
        report_failure(notifier, failure, reply_to=reply_to)
        raise
    run_succeeded(notifier)
    return result


__all__ = [
    "MAX_COUNTER",
    "IngestResult",
    "free_name",
    "ingest",
    "run_ingest",
    "still_uploaded",
    "target_name",
]
