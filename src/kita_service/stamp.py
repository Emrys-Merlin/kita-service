"""The optional stamp: a short text drawn onto page images, in a box so it stays legible.

`stamp_image` is a pure function of an image, a text and a `StampStyle`; `stamp_pages` applies it
to the rendered page files between rendering and sending. Sizes are fractions of the page height,
so the stamp looks the same at any render resolution.
"""

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from kita_service.errors import ConfigError

MIN_FONT_PX = 6
"""Text wider than the page shrinks down to this size; beyond it, it is cut off at the edge."""
PADDING = 0.3
"""Space between the text and the edge of its box, as a fraction of the font size."""

Color = tuple[int, int, int, int]
Font = ImageFont.FreeTypeFont | ImageFont.ImageFont

_HEX_COLOR = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{8})")


class Position(StrEnum):
    TOP_LEFT = "top-left"
    TOP_CENTER = "top-center"
    TOP_RIGHT = "top-right"
    BOTTOM_LEFT = "bottom-left"
    BOTTOM_CENTER = "bottom-center"
    BOTTOM_RIGHT = "bottom-right"

    @property
    def top(self) -> bool:
        return self.value.startswith("top")

    @property
    def horizontal(self) -> str:
        """`left`, `center` or `right`."""
        return self.value.split("-", 1)[1]


class Pages(StrEnum):
    FIRST = "first"
    ALL = "all"


class StampError(Exception):
    """A page image could not be stamped; the message names the file."""


@dataclass(frozen=True)
class StampStyle:
    """Where and how the stamp is drawn. Sizes are fractions of the page height."""

    position: Position = Position.TOP_RIGHT
    font_size: float = 0.025
    margin: float = 0.015
    color: Color = (0, 0, 0, 255)
    background: Color = (255, 255, 255, 204)
    font: Path | None = None
    """A TrueType/OpenType font file; `None` is Pillow's bundled font."""


def parse_color(raw: object, where: str) -> Color:
    """`#rrggbb` or `#rrggbbaa` as (r, g, b, a); `ConfigError` otherwise."""
    if not isinstance(raw, str) or not _HEX_COLOR.fullmatch(raw):
        raise ConfigError(f"{where}: must be a colour as #rrggbb or #rrggbbaa, got {raw!r}")
    digits = raw[1:] + ("" if len(raw) == 9 else "ff")
    r, g, b, a = (int(digits[i : i + 2], 16) for i in range(0, 8, 2))
    return (r, g, b, a)


def color_hex(color: Color) -> str:
    """The colour as `#rrggbbaa`, for `check-config`."""
    return "#" + "".join(f"{c:02x}" for c in color)


def check_font(path: Path, where: str) -> None:
    """`ConfigError` unless `path` is a font file Pillow can load."""
    try:
        ImageFont.truetype(str(path), 12)
    except OSError as e:
        raise ConfigError(f"{where}: cannot load font {str(path)!r}: {e}") from e


@cache
def _font(path: Path | None, size: int) -> Font:
    if path is None:
        return ImageFont.load_default(size=size)
    return ImageFont.truetype(str(path), size)


def _text_size(text: str, font: Font, align: str) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of `text` drawn at the origin."""
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    left, top, right, bottom = probe.multiline_textbbox((0, 0), text, font=font, align=align)
    return int(left), int(top), int(right), int(bottom)


def stamp_image(image: Image.Image, text: str, style: StampStyle) -> Image.Image:
    """An RGB copy of `image` with `text` drawn in a box at `style.position`.

    Text wider than the page (less the margins) shrinks until it fits, down to `MIN_FONT_PX`;
    beyond that it is cut off at the page edge. An empty text returns an unchanged copy.
    """
    if not text:
        return image.copy()
    width, height = image.size
    align = style.position.horizontal
    margin = round(style.margin * height)
    size = max(MIN_FONT_PX, round(style.font_size * height))
    while True:
        font = _font(style.font, size)
        pad = max(1, round(size * PADDING))
        left, top, right, bottom = _text_size(text, font, align)
        available = width - 2 * margin - 2 * pad
        if right - left <= available or size <= MIN_FONT_PX:
            break
        # Scale down in proportion, then by one pixel at a time if rounding leaves it too wide.
        size = max(MIN_FONT_PX, min(size - 1, math.floor(size * available / (right - left))))

    box_w, box_h = right - left + 2 * pad, bottom - top + 2 * pad
    if box_w > width - 2 * margin:
        x = margin  # too wide even at the smallest size: keep the start, cut off the end
    elif align == "left":
        x = margin
    elif align == "center":
        x = (width - box_w) // 2
    else:
        x = width - margin - box_w
    y = margin if style.position.top else height - margin - box_h

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rectangle((x, y, x + box_w - 1, y + box_h - 1), fill=style.background)
    draw.multiline_text(
        (x + pad - left, y + pad - top), text, font=font, fill=style.color, align=align
    )
    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def stamp_pages(
    pages: Sequence[Path],
    text_for: Callable[[int], str],
    which: Pages,
    style: StampStyle,
    jpeg_quality: int,
) -> list[Path]:
    """Stamp the page files in place (`which` pages; page numbers are 1-based) and re-save them
    as JPEG. `text_for(page)` gives the text; a page whose text is empty is left untouched.
    Returns the files that were stamped."""
    chosen = pages[:1] if which is Pages.FIRST else pages
    stamped = []
    for number, path in enumerate(chosen, start=1):
        text = text_for(number)
        if not text:
            continue
        try:
            with Image.open(path) as image:
                image.load()
                result = stamp_image(image, text, style)
        except (UnidentifiedImageError, OSError) as e:
            raise StampError(f"stamp: cannot read page image {path}: {e}") from e
        result.save(path, "JPEG", quality=jpeg_quality)
        stamped.append(path)
    return stamped


__all__ = [
    "MIN_FONT_PX",
    "Color",
    "Pages",
    "Position",
    "StampError",
    "StampStyle",
    "check_font",
    "color_hex",
    "parse_color",
    "stamp_image",
    "stamp_pages",
]
