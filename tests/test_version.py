from importlib.metadata import version

import pytest

import kita_service
from kita_service.cli import main


def test_version_flag_prints_version(monkeypatch, capsys) -> None:
    monkeypatch.setattr(kita_service, "__version__", "1.2.3")
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == "1.2.3\n"


def test_version_comes_from_package_metadata() -> None:
    assert kita_service.__version__ == version("kita-service")


def test_help_names_the_command(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("usage: kita-service")


def test_without_arguments_prints_help(capsys) -> None:
    assert main([]) == 0
    assert "usage: kita-service" in capsys.readouterr().out
