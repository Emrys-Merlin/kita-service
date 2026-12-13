"""The stamp on small images generated in-process; no pdftoppm."""

import io
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from kita_service.config import ConfigError
from kita_service.stamp import (
    MIN_FONT_PX,
    Pages,
    Position,
    StampError,
    StampStyle,
    check_font,
    color_hex,
    parse_color,
    stamp_image,
    stamp_pages,
)

WIDTH, HEIGHT = 400, 600
# An opaque box, so the whole stamp differs from the white test page.
BOXED = StampStyle(background=(0, 0, 0, 255), color=(255, 255, 255, 255))


def page(width: int = WIDTH, height: int = HEIGHT, color: str = "white") -> Image.Image:
    return Image.new("RGB", (width, height), color)


def changed_box(before: Image.Image, after: Image.Image) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) of the pixels that differ, or None."""
    return ImageChops.difference(before.convert("RGB"), after.convert("RGB")).getbbox()


def jpeg(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


# The corner each position stamps, and the quarter of the page that must stay untouched.
CORNERS = {
    Position.TOP_LEFT: ("top", "left"),
    Position.TOP_CENTER: ("top", "center"),
    Position.TOP_RIGHT: ("top", "right"),
    Position.BOTTOM_LEFT: ("bottom", "left"),
    Position.BOTTOM_CENTER: ("bottom", "center"),
    Position.BOTTOM_RIGHT: ("bottom", "right"),
}


@pytest.mark.parametrize("position", list(Position))
def test_stamp_lands_in_its_corner(position: Position) -> None:
    before = page()
    after = stamp_image(before, "KW 51/2026", replace(BOXED, position=position))
    assert after.size == before.size
    box = changed_box(before, after)
    assert box is not None
    left, top, right, bottom = box
    vertical, horizontal = CORNERS[position]
    margin = round(0.015 * HEIGHT)
    if vertical == "top":
        assert top == margin
        assert bottom < HEIGHT // 4
    else:
        assert bottom == HEIGHT - margin
        assert top > HEIGHT * 3 // 4
    match horizontal:
        case "left":
            assert left == margin
            assert right < WIDTH // 2
        case "right":
            assert right == WIDTH - margin
            assert left > WIDTH // 2
        case "center":
            assert abs((left + right) / 2 - WIDTH / 2) <= 1
    # The opposite corner is untouched.
    opposite = (
        (0, HEIGHT // 2) if vertical == "top" else (0, 0),
        (WIDTH // 2, 0) if horizontal == "left" else (0, 0),
    )
    y0, x0 = opposite[0][1], opposite[1][0]
    quarter = (x0, y0, x0 + WIDTH // 2, y0 + HEIGHT // 2)
    if horizontal == "center":
        quarter = (0, y0, WIDTH, y0 + HEIGHT // 2)
    assert changed_box(before.crop(quarter), after.crop(quarter)) is None


def test_colors_are_used() -> None:
    style = StampStyle(color=(255, 0, 0, 255), background=(0, 0, 255, 255), font_size=0.1)
    after = stamp_image(page(), "X", style)
    colors = {rgb for _, rgb in after.getcolors(WIDTH * HEIGHT) or []}
    assert (0, 0, 255) in colors  # the box
    assert (255, 0, 0) in colors  # the text
    # The default box is translucent white: on a dark page it is light grey, not white.
    dark = page(color="black")
    box = stamp_image(dark, "X", StampStyle()).getpixel((WIDTH - 12, 12))
    assert box == (204, 204, 204)


def test_transparent_background_keeps_the_page() -> None:
    before = page(color="#336699")
    style = StampStyle(background=(255, 255, 255, 0), color=(255, 255, 255, 0))
    assert changed_box(before, stamp_image(before, "invisible", style)) is None


def test_size_is_relative_to_the_page() -> None:
    small, large = page(400, 600), page(800, 1200)
    box_small = changed_box(small, stamp_image(small, "KW 51", BOXED))
    box_large = changed_box(large, stamp_image(large, "KW 51", BOXED))
    assert box_small
    assert box_large
    height_small = box_small[3] - box_small[1]
    height_large = box_large[3] - box_large[1]
    assert 1.8 < height_large / height_small < 2.2


def test_multi_line_text_is_taller() -> None:
    one = changed_box(page(), stamp_image(page(), "KW 51/2026", BOXED))
    two = changed_box(page(), stamp_image(page(), "KW 51/2026\nSommerfest", BOXED))
    assert one
    assert two
    assert two[3] - two[1] > 1.5 * (one[3] - one[1])


def test_long_text_shrinks_to_fit() -> None:
    before = page()
    style = replace(BOXED, font_size=0.05)
    after = stamp_image(before, "Ein sehr langer Stempeltext, " * 3, style)
    box = changed_box(before, after)
    assert box is not None
    margin = round(style.margin * HEIGHT)
    assert box[0] >= margin
    assert box[2] <= WIDTH - margin
    # It got smaller than the configured 30 px text, but no smaller than the minimum.
    assert box[3] - box[1] < 0.05 * HEIGHT


def test_text_too_long_even_at_the_minimum_is_cut_off() -> None:
    before = page()
    after = stamp_image(before, "W" * 500, BOXED)
    assert after.size == before.size
    box = changed_box(before, after)
    assert box is not None
    margin = round(0.015 * HEIGHT)
    assert box[0] == margin  # the start stays visible, the rest runs off the right edge
    assert box[2] == WIDTH
    assert box[3] - box[1] >= MIN_FONT_PX


def test_empty_text_changes_nothing() -> None:
    before = page()
    assert changed_box(before, stamp_image(before, "", StampStyle())) is None


def test_grayscale_and_tiny_pages() -> None:
    gray = Image.new("L", (100, 50), 255)
    result = stamp_image(gray, "KW 51", StampStyle())
    assert result.mode == "RGB"
    assert result.size == (100, 50)
    stamp_image(Image.new("RGB", (5, 5), "white"), "KW 51", StampStyle())  # does not crash


def write_pages(folder: Path, count: int) -> list[Path]:
    paths = []
    for n in range(1, count + 1):
        path = folder / f"page-{n}.jpg"
        path.write_bytes(jpeg(page()))
        paths.append(path)
    return paths


@pytest.mark.parametrize(("which", "expected"), [(Pages.FIRST, [1]), (Pages.ALL, [1, 2, 3])])
def test_stamp_pages(tmp_path: Path, which: Pages, expected: list[int]) -> None:
    paths = write_pages(tmp_path, 3)
    original = [p.read_bytes() for p in paths]
    texts: list[int] = []

    def text_for(number: int) -> str:
        texts.append(number)
        return f"Seite {number}"

    stamped = stamp_pages(paths, text_for, which, StampStyle(), 90)
    assert stamped == [paths[n - 1] for n in expected]
    assert texts == expected
    for n, path in enumerate(paths, start=1):
        if n in expected:
            assert path.read_bytes() != original[n - 1]
            with Image.open(path) as image:
                assert image.format == "JPEG"
                assert image.size == (WIDTH, HEIGHT)
        else:
            assert path.read_bytes() == original[n - 1]


def test_stamp_pages_skips_empty_text(tmp_path: Path) -> None:
    paths = write_pages(tmp_path, 2)
    original = [p.read_bytes() for p in paths]
    assert stamp_pages(paths, lambda n: "", Pages.ALL, StampStyle(), 90) == []
    assert [p.read_bytes() for p in paths] == original


def test_stamp_pages_unreadable_image(tmp_path: Path) -> None:
    bad = tmp_path / "page-1.jpg"
    bad.write_bytes(b"not an image")
    with pytest.raises(StampError, match=r"page-1\.jpg"):
        stamp_pages([bad], lambda n: "x", Pages.FIRST, StampStyle(), 90)


@pytest.mark.parametrize(
    ("raw", "color"),
    [
        ("#000000", (0, 0, 0, 255)),
        ("#FFffFF", (255, 255, 255, 255)),
        ("#ffffffcc", (255, 255, 255, 204)),
        ("#12345600", (0x12, 0x34, 0x56, 0)),
    ],
)
def test_parse_color(raw: str, color: tuple[int, int, int, int]) -> None:
    assert parse_color(raw, "stamp.color") == color
    assert color_hex(color) == (raw.lower() if len(raw) == 9 else raw.lower() + "ff")


@pytest.mark.parametrize("raw", ["red", "#fff", "#ffff", "#gggggg", "000000", "#0000000", 0, None])
def test_parse_color_invalid(raw: object) -> None:
    with pytest.raises(ConfigError, match=r"stamp\.color"):
        parse_color(raw, "stamp.color")


def test_check_font(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"stamp\.font: cannot load font"):
        check_font(tmp_path / "missing.ttf", "stamp.font")
    not_a_font = tmp_path / "x.ttf"
    not_a_font.write_bytes(b"nope")
    with pytest.raises(ConfigError, match=r"stamp\.font"):
        check_font(not_a_font, "stamp.font")
