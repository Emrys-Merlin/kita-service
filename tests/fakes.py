"""Test doubles: no pdftoppm, no network."""

from pathlib import Path

JPEG_MAGIC = b"\xff\xd8\xff\xe0fake"


class FakeRenderer:
    """Writes `pages` tiny JPEG-magic files and records its calls."""

    def __init__(self, pages: int = 3) -> None:
        self.pages = pages
        self.calls: list[tuple[Path, Path, int, int]] = []

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        self.calls.append((pdf, out_dir, dpi, jpeg_quality))
        files = []
        for n in range(1, self.pages + 1):
            path = out_dir / f"page-{n}.jpg"
            path.write_bytes(JPEG_MAGIC)
            files.append(path)
        return files
