"""One post: page images as album(s) and, optionally, the PDF. Planning, checking and sending.

The plan is a pure function of the pages, the PDF and the caption; the dry run writes it out and
the real run sends exactly it, so `plan.txt` shows what would be sent. A PDF over Telegram's
document limit can be left out of the plan (`skip_large_document`): a notice step in its place
tells the operator.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from kita_service.telegram import TelegramClient
from kita_service.templates import CAPTION_LIMIT, caption_length

ALBUM_MAX = 10
"""Telegram's media groups hold 2-10 items."""
PHOTO_MAX_BYTES = 10_000_000
PHOTO_MAX_SIDES = 10_000
"""Width plus height of a photo, in pixels."""
PHOTO_MAX_RATIO = 20
DOCUMENT_MAX_BYTES = 50_000_000


class PostError(Exception):
    """The post cannot be sent as planned (a Telegram limit is exceeded); nothing was sent."""


class Kind(StrEnum):
    PHOTO = "photo"
    ALBUM = "album"
    DOCUMENT = "document"
    PDF_TOO_LARGE = "notice:pdf_too_large"
    """The PDF was left out (over `DOCUMENT_MAX_BYTES`): a text notice; `files` holds the PDF."""


@dataclass(frozen=True)
class Step:
    """One Telegram message (or album): what to send, and which pages (1-based) it holds.

    `text`: a notice's text; an empty one sends nothing.
    """

    kind: Kind
    files: tuple[Path, ...]
    caption: str | None = None
    first_page: int = 0
    last_page: int = 0
    text: str = ""


def split_albums(pages: int, max_size: int = ALBUM_MAX) -> list[range]:
    """Split `pages` into `ceil(pages / max_size)` near-equal runs, larger ones first.

    11 pages give 6 + 5, so no album of two or more pages ever ends with a single item.
    The ranges are 0-based page indexes.
    """
    if pages <= 0:
        return []
    count = math.ceil(pages / max_size)
    base, extra = divmod(pages, count)
    ranges, start = [], 0
    for i in range(count):
        size = base + (1 if i < extra else 0)
        ranges.append(range(start, start + size))
        start += size
    return ranges


def plan_post(pages: Sequence[Path], pdf: Path, caption: str | None, send_pdf: bool) -> list[Step]:
    """The messages of one post, in order. The caption goes only on the very first item."""
    caption = caption or None
    steps: list[Step] = []
    if len(pages) == 1:
        steps.append(Step(Kind.PHOTO, (pages[0],), caption, 1, 1))
    else:
        for i, run in enumerate(split_albums(len(pages))):
            files = tuple(pages[run.start : run.stop])
            steps.append(
                Step(Kind.ALBUM, files, caption if i == 0 else None, run.start + 1, run.stop)
            )
    if send_pdf:
        steps.append(Step(Kind.DOCUMENT, (pdf,), caption if not steps else None))
    return steps


def document_too_large(path: Path) -> bool:
    """Whether `path` is over Telegram's limit for a document a bot sends."""
    return path.stat().st_size > DOCUMENT_MAX_BYTES


def skip_large_document(steps: Sequence[Step], notice: Callable[[Path], str]) -> list[Step]:
    """`steps` with every document over Telegram's limit replaced by a notice step.

    `notice(pdf)` gives the notice's text (empty: the notice sends nothing). The other steps,
    and their keys, stay as they are.
    """
    return [
        Step(Kind.PDF_TOO_LARGE, step.files, text=notice(step.files[0]))
        if step.kind is Kind.DOCUMENT and document_too_large(step.files[0])
        else step
        for step in steps
    ]


def describe_plan(steps: Sequence[Step]) -> str:
    """The plan in words, one line per message, for `plan.txt`."""
    lines = []
    albums = 0
    for step in steps:
        with_caption = ", with caption" if step.caption else ""
        match step.kind:
            case Kind.PHOTO:
                lines.append(f"photo: page {step.first_page}{with_caption}")
            case Kind.ALBUM:
                albums += 1
                lines.append(
                    f"album {albums}: pages {step.first_page}-{step.last_page}{with_caption}"
                )
            case Kind.DOCUMENT:
                lines.append(f"document: {step.files[0].name}{with_caption}")
            case Kind.PDF_TOO_LARGE:
                pdf = step.files[0]
                lines.append(
                    f"document: skipped, {pdf.name} is {format_size(pdf.stat().st_size)}, over "
                    f"the {format_size(DOCUMENT_MAX_BYTES)} limit"
                )
                lines.append("notice:" if step.text else "notice: none (the text is empty)")
                lines.extend(f"  {line}" for line in step.text.splitlines())
    if not steps:
        lines.append("nothing to send")
    caption = next((step.caption for step in steps if step.caption), None)
    lines.append("caption:" if caption else "caption: none")
    if caption:
        lines.extend(f"  {line}" for line in caption.splitlines())
    return "\n".join(lines) + "\n"


def check_post(steps: Sequence[Step]) -> None:
    """Raise `PostError` if a message breaks one of Telegram's limits. Sends and changes nothing."""
    problems = []
    for step in steps:
        if step.caption and caption_length(step.caption) > CAPTION_LIMIT:
            problems.append(
                f"caption is {caption_length(step.caption)} characters, "
                f"Telegram allows {CAPTION_LIMIT}"
            )
        if step.kind is Kind.PDF_TOO_LARGE:
            continue  # its file is not sent
        for path in step.files:
            problems.extend(_file_problems(step.kind, path))
    if problems:
        raise PostError("cannot send the post: " + "; ".join(problems))


def step_keys(steps: Sequence[Step]) -> list[str]:
    """The state database's key of each step: `photo`, `album:1`, `album:2`, …, `document` (or
    `notice:pdf_too_large` in its place).

    Deterministic for the same PDF, so a resumed post knows which steps were already sent.
    """
    keys: list[str] = []
    albums = 0
    for step in steps:
        if step.kind is Kind.ALBUM:
            albums += 1
            keys.append(f"{Kind.ALBUM}:{albums}")
        else:
            keys.append(str(step.kind))
    return keys


def send_step(client: TelegramClient, chat_id: str, step: Step) -> list[int]:
    """Send one planned message (or album); the ids of the sent message(s)."""
    match step.kind:
        case Kind.PHOTO:
            return [client.send_photo(chat_id, step.files[0], step.caption)]
        case Kind.ALBUM:
            return list(client.send_media_group(chat_id, step.files, step.caption))
        case Kind.DOCUMENT:
            return [client.send_document(chat_id, step.files[0], step.caption)]
        case Kind.PDF_TOO_LARGE:
            return [client.send_message(chat_id, step.text)] if step.text else []


def send_post(client: TelegramClient, chat_id: str, steps: Sequence[Step]) -> list[int]:
    """Send the planned messages in order; the ids of every sent message."""
    return [message_id for step in steps for message_id in send_step(client, chat_id, step)]


def _file_problems(kind: Kind, path: Path) -> list[str]:
    size = path.stat().st_size
    if kind is Kind.DOCUMENT:
        if size > DOCUMENT_MAX_BYTES:
            return [
                f"{path.name} is {format_size(size)}, documents may have at most "
                f"{format_size(DOCUMENT_MAX_BYTES)}"
            ]
        return []
    problems = []
    if size > PHOTO_MAX_BYTES:
        problems.append(
            f"{path.name} is {format_size(size)}, photos may have at most "
            f"{format_size(PHOTO_MAX_BYTES)}"
        )
    try:
        width, height = jpeg_size(path.read_bytes())
    except ValueError as e:
        return [*problems, f"{path.name}: {e}"]
    if width + height > PHOTO_MAX_SIDES:
        problems.append(
            f"{path.name} is {width}x{height} px, width + height may be at most {PHOTO_MAX_SIDES} "
            "(lower render.dpi)"
        )
    if max(width, height) > PHOTO_MAX_RATIO * min(width, height):
        problems.append(
            f"{path.name} is {width}x{height} px, the sides may differ by a factor of at most "
            f"{PHOTO_MAX_RATIO}"
        )
    return problems


def format_size(size: int) -> str:
    """`size` bytes for people, in MB (10^6 bytes) with one decimal: `557.0 MB`."""
    return f"{size / 1_000_000:.1f} MB"


_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_STANDALONE_MARKERS = frozenset({0x01, *range(0xD0, 0xD8)})


def jpeg_size(data: bytes) -> tuple[int, int]:
    """(width, height) from a JPEG's start-of-frame header; `ValueError` if there is none."""
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("not a JPEG file")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError("corrupt JPEG header")
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker in _STANDALONE_MARKERS:
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2 : pos + 4])
        if marker in _SOF_MARKERS:
            if pos + 9 > len(data):
                break
            height = int.from_bytes(data[pos + 5 : pos + 7])
            width = int.from_bytes(data[pos + 7 : pos + 9])
            if not width or not height:
                raise ValueError("JPEG without a size")
            return width, height
        if marker in (0xD9, 0xDA) or length < 2:  # end of image, start of scan: no frame header
            break
        pos += 2 + length
    raise ValueError("no JPEG frame header found")


__all__ = [
    "ALBUM_MAX",
    "DOCUMENT_MAX_BYTES",
    "PHOTO_MAX_BYTES",
    "PHOTO_MAX_RATIO",
    "PHOTO_MAX_SIDES",
    "Kind",
    "PostError",
    "Step",
    "check_post",
    "describe_plan",
    "document_too_large",
    "format_size",
    "jpeg_size",
    "plan_post",
    "send_post",
    "send_step",
    "skip_large_document",
    "split_albums",
    "step_keys",
]
