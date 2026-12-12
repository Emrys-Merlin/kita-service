"""Page rendering: PDF to one JPEG per page. `pdftoppm` (poppler-utils) is behind an interface."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

PAGE_GLOB = "page-*.jpg"
_PAGE_NUMBER = re.compile(r"page-(\d+)\.jpg")


class RenderError(Exception):
    """Rendering failed; the message names the step."""


class PageRenderer(Protocol):
    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        """Render every page of `pdf` into `out_dir` as `page-N.jpg`; the files in page order."""
        ...


Runner = Callable[[list[str]], object]


def _run(cmd: list[str]) -> object:
    return subprocess.run(cmd, check=True, capture_output=True, text=True)


def clear_pages(out_dir: Path) -> None:
    """Remove the `page-*.jpg` files of an earlier run; everything else stays."""
    for old in out_dir.glob(PAGE_GLOB):
        old.unlink()


def _page_number(path: Path) -> int:
    match = _PAGE_NUMBER.fullmatch(path.name)
    return int(match.group(1)) if match else -1


class PdftoppmRenderer:
    """Renders with the `pdftoppm` binary."""

    def __init__(self, runner: Runner = _run) -> None:
        self._runner = runner

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        cmd = [
            "pdftoppm",
            "-jpeg",
            "-jpegopt",
            f"quality={jpeg_quality}",
            "-r",
            str(dpi),
            str(pdf),
            str(out_dir / "page"),
        ]
        try:
            self._runner(cmd)
        except FileNotFoundError:
            raise RenderError("render: pdftoppm not found (install poppler-utils)") from None
        except subprocess.CalledProcessError as e:
            stderr = (e.stderr or "").strip()
            raise RenderError(
                f"render: pdftoppm failed with exit code {e.returncode}: {stderr}"
            ) from e
        pages = sorted(out_dir.glob(PAGE_GLOB), key=_page_number)
        if not pages:
            raise RenderError(f"render: pdftoppm produced no pages from {pdf}")
        return pages
