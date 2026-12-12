import subprocess
from pathlib import Path

import pytest

from kita_service.render import PdftoppmRenderer, RenderError, clear_pages


class Runner:
    def __init__(self, pages: int = 0, error: Exception | None = None) -> None:
        self.pages = pages
        self.error = error
        self.cmds: list[list[str]] = []
        self.out_dir: Path | None = None

    def __call__(self, cmd: list[str]) -> None:
        self.cmds.append(cmd)
        if self.error:
            raise self.error
        for n in range(1, self.pages + 1):
            # pdftoppm pads the number to the page count's width.
            width = len(str(self.pages))
            Path(f"{cmd[-1]}-{n:0{width}d}.jpg").write_bytes(b"x")


def test_command_line(tmp_path: Path) -> None:
    runner = Runner(pages=1)
    PdftoppmRenderer(runner).render(Path("in.pdf"), tmp_path, 120, 80)
    assert runner.cmds == [
        [
            "pdftoppm",
            "-jpeg",
            "-jpegopt",
            "quality=80",
            "-r",
            "120",
            "in.pdf",
            str(tmp_path / "page"),
        ]
    ]


def test_numeric_sort(tmp_path: Path) -> None:
    pages = PdftoppmRenderer(Runner(pages=12)).render(Path("in.pdf"), tmp_path, 150, 90)
    assert [p.name for p in pages] == [f"page-{n:02d}.jpg" for n in range(1, 13)]


def test_numeric_sort_unpadded(tmp_path: Path) -> None:
    for n in (1, 2, 10, 11, 3):
        (tmp_path / f"page-{n}.jpg").write_bytes(b"x")
    result = PdftoppmRenderer(Runner()).render(Path("in.pdf"), tmp_path, 150, 90)
    assert [p.name for p in result] == [f"page-{n}.jpg" for n in (1, 2, 3, 10, 11)]


def test_missing_binary(tmp_path: Path) -> None:
    with pytest.raises(RenderError, match="render: pdftoppm not found"):
        PdftoppmRenderer(Runner(error=FileNotFoundError())).render(Path("a.pdf"), tmp_path, 150, 90)


def test_failure_includes_stderr(tmp_path: Path) -> None:
    err = subprocess.CalledProcessError(1, "pdftoppm", stderr="Syntax Error: broken\n")
    with pytest.raises(RenderError, match=r"render: pdftoppm failed.*Syntax Error: broken"):
        PdftoppmRenderer(Runner(error=err)).render(Path("a.pdf"), tmp_path, 150, 90)


def test_no_pages(tmp_path: Path) -> None:
    with pytest.raises(RenderError, match="no pages"):
        PdftoppmRenderer(Runner(pages=0)).render(Path("a.pdf"), tmp_path, 150, 90)


def test_clear_pages(tmp_path: Path) -> None:
    (tmp_path / "page-1.jpg").write_bytes(b"x")
    (tmp_path / "keep.txt").write_text("k")
    (tmp_path / "other.jpg").write_bytes(b"x")
    clear_pages(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep.txt", "other.jpg"]
