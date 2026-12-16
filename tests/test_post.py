import re
from pathlib import Path

import pytest
from fakes import tiny_jpeg

from kita_service.post import (
    DOCUMENT_MAX_BYTES,
    PHOTO_MAX_BYTES,
    Kind,
    PostError,
    Step,
    check_post,
    describe_plan,
    document_too_large,
    format_size,
    jpeg_size,
    plan_post,
    send_post,
    skip_large_document,
    split_albums,
    step_keys,
)
from kita_service.telegram import FakeTelegramClient

CHAT = "123456789"
CAPTION = "Neuer Plan für KW 50"


@pytest.mark.parametrize(
    ("pages", "sizes"),
    [
        (0, []),
        (1, [1]),
        (2, [2]),
        (10, [10]),
        (11, [6, 5]),
        (19, [10, 9]),
        (20, [10, 10]),
        (21, [7, 7, 7]),
        (22, [8, 7, 7]),
        (31, [8, 8, 8, 7]),
    ],
)
def test_split_albums(pages: int, sizes: list[int]) -> None:
    ranges = split_albums(pages)
    assert [len(r) for r in ranges] == sizes
    assert [i for r in ranges for i in r] == list(range(pages))


@pytest.mark.parametrize("pages", range(2, 101))
def test_split_albums_never_a_single_item(pages: int) -> None:
    sizes = [len(r) for r in split_albums(pages)]
    assert all(2 <= size <= 10 for size in sizes)
    assert max(sizes) - min(sizes) <= 1


def make_pages(tmp_path: Path, n: int) -> list[Path]:
    pages = []
    for i in range(1, n + 1):
        page = tmp_path / f"page-{i:02d}.jpg"
        page.write_bytes(tiny_jpeg())
        pages.append(page)
    return pages


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "KW50.pdf"
    path.write_bytes(b"%PDF-1.4")
    return path


EXPECTED_GROUPS = {1: [], 2: [2], 10: [10], 11: [6, 5], 20: [10, 10], 21: [7, 7, 7]}


@pytest.mark.parametrize("pages", [1, 2, 10, 11, 20, 21])
@pytest.mark.parametrize("send_pdf", [True, False])
def test_send_post(tmp_path: Path, pdf: Path, pages: int, send_pdf: bool) -> None:
    files = make_pages(tmp_path, pages)
    client = FakeTelegramClient()
    steps = plan_post(files, pdf, CAPTION, send_pdf)
    check_post(steps)
    ids = send_post(client, CHAT, steps)

    methods = [call.method for call in client.calls]
    if pages == 1:
        expected = ["sendPhoto"]
    else:
        expected = ["sendMediaGroup"] * len(EXPECTED_GROUPS[pages])
        assert [len(c.files) for c in client.calls[: len(expected)]] == EXPECTED_GROUPS[pages]
    if send_pdf:
        expected.append("sendDocument")
        assert client.calls[-1].files == (pdf,)
    assert methods == expected
    sent_pages = [f for call in client.calls if call.method != "sendDocument" for f in call.files]
    assert sent_pages == files
    assert [call.caption for call in client.calls] == [CAPTION] + [None] * (len(expected) - 1)
    assert all(call.chat_id == CHAT for call in client.calls)
    assert ids == list(range(1, pages + (2 if send_pdf else 1)))


def test_no_caption(tmp_path: Path, pdf: Path) -> None:
    steps = plan_post(make_pages(tmp_path, 11), pdf, None, True)
    assert [step.caption for step in steps] == [None, None, None]
    assert plan_post(make_pages(tmp_path, 3), pdf, "", True)[0].caption is None


def test_describe_plan(tmp_path: Path, pdf: Path) -> None:
    steps = plan_post(make_pages(tmp_path, 11), pdf, "Neuer Plan\nKW 50", True)
    assert describe_plan(steps) == (
        "album 1: pages 1-6, with caption\n"
        "album 2: pages 7-11\n"
        "document: KW50.pdf\n"
        "caption:\n"
        "  Neuer Plan\n"
        "  KW 50\n"
    )


def test_describe_plan_single_page_no_caption(tmp_path: Path, pdf: Path) -> None:
    steps = plan_post(make_pages(tmp_path, 1), pdf, None, False)
    assert describe_plan(steps) == "photo: page 1\ncaption: none\n"


def test_check_caption_too_long(tmp_path: Path, pdf: Path) -> None:
    check_post(plan_post(make_pages(tmp_path, 2), pdf, "x" * 1024, True))
    # Emoji count twice, as Telegram counts UTF-16 code units.
    with pytest.raises(PostError, match="caption is 1026 characters"):
        check_post(plan_post(make_pages(tmp_path, 2), pdf, "😀" * 513, True))


def test_check_photo_too_large(tmp_path: Path, pdf: Path) -> None:
    pages = make_pages(tmp_path, 2)
    pages[1].write_bytes(tiny_jpeg(padding=PHOTO_MAX_BYTES))
    with pytest.raises(
        PostError, match=re.escape("page-02.jpg is 10.0 MB, photos may have at most")
    ):
        check_post(plan_post(pages, pdf, None, True))


def test_check_photo_too_many_pixels(tmp_path: Path, pdf: Path) -> None:
    pages = make_pages(tmp_path, 2)
    pages[0].write_bytes(tiny_jpeg(4000, 6001))
    with pytest.raises(PostError, match=r"page-01.jpg is 4000x6001 px.*lower render.dpi"):
        check_post(plan_post(pages, pdf, None, True))
    pages[0].write_bytes(tiny_jpeg(4000, 6000))
    check_post(plan_post(pages, pdf, None, True))


def test_check_photo_ratio(tmp_path: Path, pdf: Path) -> None:
    pages = make_pages(tmp_path, 1)
    pages[0].write_bytes(tiny_jpeg(100, 2001))
    with pytest.raises(PostError, match="factor of at most 20"):
        check_post(plan_post(pages, pdf, None, False))


def test_check_not_a_jpeg(tmp_path: Path, pdf: Path) -> None:
    pages = make_pages(tmp_path, 1)
    pages[0].write_bytes(b"GIF89a")
    with pytest.raises(PostError, match=re.escape("page-01.jpg: not a JPEG file")):
        check_post(plan_post(pages, pdf, None, False))


def test_check_document_too_large(tmp_path: Path, pdf: Path) -> None:
    pdf.write_bytes(b"\0" * (DOCUMENT_MAX_BYTES + 1))
    steps = plan_post(make_pages(tmp_path, 1), pdf, None, True)
    with pytest.raises(
        PostError, match=re.escape("KW50.pdf is 50.0 MB, documents may have at most")
    ):
        check_post(steps)
    check_post(plan_post(make_pages(tmp_path, 1), pdf, None, False))


def test_check_reports_every_problem(tmp_path: Path, pdf: Path) -> None:
    pages = make_pages(tmp_path, 2)
    for page in pages:
        page.write_bytes(tiny_jpeg(9000, 9000))
    with pytest.raises(PostError) as e:
        check_post(plan_post(pages, pdf, None, True))
    assert "page-01.jpg" in str(e.value)
    assert "page-02.jpg" in str(e.value)


def test_jpeg_size() -> None:
    assert jpeg_size(tiny_jpeg(1240, 1754)) == (1240, 1754)
    assert jpeg_size(tiny_jpeg(3, 5, padding=70000)) == (3, 5)


@pytest.mark.parametrize(
    "data",
    [b"", b"\xff\xd8", b"\xff\xd8\xff\xd9", b"\xff\xd8\xff\xda\x00\x02", b"\xff\xd8garbage"],
)
def test_jpeg_size_invalid(data: bytes) -> None:
    with pytest.raises(ValueError, match="JPEG"):
        jpeg_size(data)


def test_document_step_keeps_caption_without_pages(pdf: Path) -> None:
    assert plan_post([], pdf, CAPTION, True) == [Step(Kind.DOCUMENT, (pdf,), CAPTION)]


def sparse(path: Path, size: int) -> Path:
    """Make `path` `size` bytes long without writing them (a sparse file)."""
    with path.open("r+b" if path.exists() else "wb") as f:
        f.truncate(size)
    return path


def notice(path: Path) -> str:
    return f"{path.name}: {format_size(path.stat().st_size)} > {format_size(DOCUMENT_MAX_BYTES)}"


def test_format_size() -> None:
    assert format_size(DOCUMENT_MAX_BYTES) == "50.0 MB"
    assert format_size(557_000_000) == "557.0 MB"


def test_document_too_large(pdf: Path) -> None:
    assert not document_too_large(sparse(pdf, DOCUMENT_MAX_BYTES))
    assert document_too_large(sparse(pdf, DOCUMENT_MAX_BYTES + 1))


def test_skip_large_document(tmp_path: Path, pdf: Path) -> None:
    sparse(pdf, 557_000_000)
    pages = make_pages(tmp_path, 14)
    steps = skip_large_document(plan_post(pages, pdf, CAPTION, True), notice)
    assert [step.kind for step in steps] == [Kind.ALBUM, Kind.ALBUM, Kind.PDF_TOO_LARGE]
    assert steps[2] == Step(Kind.PDF_TOO_LARGE, (pdf,), text="KW50.pdf: 557.0 MB > 50.0 MB")
    assert step_keys(steps) == ["album:1", "album:2", "notice:pdf_too_large"]
    check_post(steps)  # the PDF is not sent, so it breaks no limit
    client = FakeTelegramClient()
    send_post(client, CHAT, steps)
    assert [(c.method, c.caption, c.text) for c in client.calls] == [
        ("sendMediaGroup", CAPTION, None),
        ("sendMediaGroup", None, None),
        ("sendMessage", None, "KW50.pdf: 557.0 MB > 50.0 MB"),
    ]
    assert describe_plan(steps) == (
        "album 1: pages 1-7, with caption\n"
        "album 2: pages 8-14\n"
        "document: skipped, KW50.pdf is 557.0 MB, over the 50.0 MB limit\n"
        "notice:\n"
        "  KW50.pdf: 557.0 MB > 50.0 MB\n"
        f"caption:\n  {CAPTION}\n"
    )


def test_skip_large_document_empty_notice(tmp_path: Path, pdf: Path) -> None:
    sparse(pdf, DOCUMENT_MAX_BYTES + 1)
    steps = plan_post(make_pages(tmp_path, 1), pdf, CAPTION, True)
    steps = skip_large_document(steps, lambda _: "")
    assert steps[1] == Step(Kind.PDF_TOO_LARGE, (pdf,))
    client = FakeTelegramClient()
    assert len(send_post(client, CHAT, steps)) == 1
    assert [c.method for c in client.calls] == ["sendPhoto"]
    assert "notice: none (the text is empty)\n" in describe_plan(steps)


def test_skip_large_document_keeps_small_pdf(tmp_path: Path, pdf: Path) -> None:
    steps = plan_post(make_pages(tmp_path, 2), pdf, CAPTION, True)
    assert skip_large_document(steps, notice) == steps
    sparse(pdf, DOCUMENT_MAX_BYTES)
    assert skip_large_document(steps, notice) == steps


def test_check_still_fails_on_other_problems(tmp_path: Path, pdf: Path) -> None:
    sparse(pdf, DOCUMENT_MAX_BYTES + 1)
    pages = make_pages(tmp_path, 1)
    pages[0].write_bytes(tiny_jpeg(9000, 9000))
    steps = skip_large_document(plan_post(pages, pdf, "x" * 1025, True), notice)
    with pytest.raises(PostError) as e:
        check_post(steps)
    assert "caption is 1025 characters" in str(e.value)
    assert "page-01.jpg is 9000x9000 px" in str(e.value)
    assert "KW50.pdf" not in str(e.value)
