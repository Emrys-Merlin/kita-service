from pathlib import Path

import pytest
from fakes import FakeRenderer

from kita_service.cli import main
from kita_service.render import RenderError

EXAMPLE = (Path(__file__).parent.parent / "config.example.toml").read_text()


@pytest.fixture(autouse=True)
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.toml").write_text(EXAMPLE)
    (tmp_path / "in.pdf").write_bytes(b"%PDF-1.4")
    return tmp_path


def test_dry_run(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    renderer = FakeRenderer(pages=2)
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, renderer) == 0
    out = capsys.readouterr().out
    assert "Dry run: 2 page(s) from in.pdf written to out/" in out
    assert "page-2.jpg" in out
    assert (workdir / "out" / "page-1.jpg").is_file()
    assert renderer.calls[0][2:] == (150, 90)


def test_stale_pages_cleared(workdir: Path) -> None:
    out = workdir / "out"
    out.mkdir()
    (out / "page-9.jpg").write_bytes(b"old")
    (out / "notes.txt").write_text("keep")
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, FakeRenderer(pages=1)) == 0
    assert not (out / "page-9.jpg").exists()
    assert (out / "notes.txt").exists()


def test_custom_out(workdir: Path) -> None:
    args = ["once", "--dry-run", "--pdf", "in.pdf", "--out", "x/y"]
    assert main(args, {}, FakeRenderer(pages=1)) == 0
    assert (workdir / "x" / "y" / "page-1.jpg").is_file()


def test_once_without_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["once", "--pdf", "in.pdf"], {}, FakeRenderer()) == 2
    assert "not implemented" in capsys.readouterr().err


def test_dry_run_needs_pdf() -> None:
    with pytest.raises(SystemExit) as e:
        main(["once", "--dry-run"], {}, FakeRenderer())
    assert e.value.code == 2


def test_missing_pdf(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["once", "--dry-run", "--pdf", "nope.pdf"], {}, FakeRenderer()) == 2
    assert "nope.pdf" in capsys.readouterr().err


def test_missing_command() -> None:
    with pytest.raises(SystemExit) as e:
        main([], {})
    assert e.value.code == 2


def test_check_config_ok(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}) == 0
    out = capsys.readouterr().out
    assert "Config OK: config.toml" in out
    assert "Europe/Berlin" in out
    assert "150 dpi" in out
    assert "Log level: INFO" in out


def test_check_config_kita_config(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "other.toml").write_text("[render]\ndpi = 100\n")
    assert main(["check-config"], {"KITA_CONFIG": "other.toml"}) == 0
    assert "100 dpi" in capsys.readouterr().out


def test_check_config_missing(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").unlink()
    assert main(["check-config"], {}) == 2
    assert "config.example.toml" in capsys.readouterr().err


def test_check_config_invalid(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text("[render]\ndpii = 1\n")
    assert main(["check-config"], {}) == 2
    assert "render.dpii" in capsys.readouterr().err


def test_bad_log_level(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {"KITA_LOG_LEVEL": "loud"}) == 2
    assert "KITA_LOG_LEVEL" in capsys.readouterr().err


def test_render_failure(capsys: pytest.CaptureFixture[str]) -> None:
    class Failing:
        def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
            raise RenderError("render: pdftoppm failed")

    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, Failing()) == 1
    assert "render: pdftoppm failed" in capsys.readouterr().err
