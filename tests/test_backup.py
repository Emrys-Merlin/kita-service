import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kita_service.backup import (
    BackupError,
    BackupResult,
    backup,
    backups,
    prune,
    snapshot_database,
)
from kita_service.cli import main
from kita_service.clock import FixedClock
from kita_service.store import Store

NOW = datetime(2026, 12, 15, 22, 30, tzinfo=UTC)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """A data volume like the container image's: database, rclone.conf, notes."""
    data = tmp_path / "data"
    data.mkdir()
    Store(data / "kita-service.db").close()
    with sqlite3.connect(data / "kita-service.db") as conn:
        conn.execute("CREATE TABLE extra (n INTEGER)")
        conn.executemany("INSERT INTO extra VALUES (?)", [(i,) for i in range(1000)])
    (data / "rclone.conf").write_text("[pcloud]\ntype = pcloud\ntoken = {secret}\n")
    note = data / "work" / "notes" / ("a" * 64)
    note.mkdir(parents=True)
    (note / "Plan KW51.pdf").write_bytes(b"%PDF-1.4")
    return data


def _run(data: Path, dest: Path, now: datetime = NOW, keep: int = 14) -> BackupResult:
    return backup(dest, data / "kita-service.db", data / "rclone.conf", data / "work", now, keep)


def _integrity(db: Path) -> list[str]:
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        return [row[0] for row in conn.execute("PRAGMA integrity_check")]
    finally:
        conn.close()


def test_backup_layout(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    result = _run(data, dest)
    assert result.folder == dest / "2026-12-15T223000Z"
    assert result.files == ["kita-service.db", "rclone.conf", "work/notes/"]
    assert result.warnings == []
    assert result.removed == []
    assert (result.folder / "rclone.conf").read_text() == (data / "rclone.conf").read_text()
    assert (result.folder / "work" / "notes" / ("a" * 64) / "Plan KW51.pdf").is_file()
    assert _integrity(result.folder / "kita-service.db") == ["ok"]
    with sqlite3.connect(result.folder / "kita-service.db") as conn:
        assert conn.execute("SELECT count(*) FROM extra").fetchone() == (1000,)
    # Nothing but the backup itself: no leftover partial folder.
    assert [p.name for p in dest.iterdir()] == ["2026-12-15T223000Z"]


def test_backup_is_private(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    dest.mkdir(mode=0o755)
    dest.chmod(0o755)
    folder = _run(data, dest).folder
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    for path in [folder, *folder.rglob("*")]:
        expected = 0o700 if path.is_dir() else 0o600
        assert stat.S_IMODE(path.stat().st_mode) == expected, path


def test_snapshot_while_the_service_writes(data: Path, tmp_path: Path) -> None:
    """A writer that holds an open transaction (the running service, halfway through a write)
    does not stop the backup, and the snapshot holds only what was committed."""
    db = data / "kita-service.db"
    service = sqlite3.connect(db, autocommit=True)
    try:
        service.execute("INSERT INTO extra VALUES (-1)")
        service.execute("BEGIN IMMEDIATE")
        service.execute("INSERT INTO extra VALUES (-2)")
        target = tmp_path / "snap.db"
        snapshot_database(db, target)
        service.execute("COMMIT")
    finally:
        service.close()
    assert _integrity(target) == ["ok"]
    with sqlite3.connect(target) as conn:
        values = {n for (n,) in conn.execute("SELECT n FROM extra WHERE n < 0")}
    assert values == {-1}
    # The snapshot opens as a state database of the current schema.
    Store(target).close()


def test_retention_keeps_exactly_n(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    dest.mkdir()
    (dest / "notes.txt").write_text("mine")
    (dest / "manual-copy").mkdir()
    folders = [_run(data, dest, NOW + timedelta(days=i), keep=3).folder for i in range(5)]
    assert backups(dest) == folders[-3:]
    assert (dest / "notes.txt").exists()
    assert (dest / "manual-copy").is_dir()


def test_retention_reports_removed(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    first = _run(data, dest, NOW).folder
    second = _run(data, dest, NOW + timedelta(days=1)).folder
    result = _run(data, dest, NOW + timedelta(days=2), keep=2)
    assert result.removed == [first]
    assert backups(dest) == [second, result.folder]
    assert prune(dest, 1) == [second]
    assert backups(dest) == [result.folder]


@pytest.mark.parametrize("keep", [0, -1])
def test_keep_must_be_positive(data: Path, tmp_path: Path, keep: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        _run(data, tmp_path / "backups", keep=keep)


def test_missing_database(data: Path, tmp_path: Path) -> None:
    (data / "kita-service.db").unlink()
    dest = tmp_path / "backups"
    with pytest.raises(BackupError, match="not found"):
        _run(data, dest)
    assert not (data / "kita-service.db").exists()
    assert backups(dest) == []


def test_corrupt_database_leaves_no_backup(data: Path, tmp_path: Path) -> None:
    (data / "kita-service.db").write_bytes(b"not a database" * 100)
    dest = tmp_path / "backups"
    with pytest.raises(BackupError, match="state database"):
        _run(data, dest)
    assert list(dest.iterdir()) == []


def test_stale_partial_removed(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    stale = dest / ".2026-12-14T223000Z.partial"
    stale.mkdir(parents=True)
    (stale / "kita-service.db").write_bytes(b"half")
    _run(data, dest)
    assert not stale.exists()


def test_existing_backup_not_overwritten(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    _run(data, dest)
    with pytest.raises(BackupError, match="already exists"):
        _run(data, dest)


def test_missing_rclone_conf_and_notes(data: Path, tmp_path: Path) -> None:
    (data / "rclone.conf").unlink()
    dest = tmp_path / "backups"
    result = backup(dest, data / "kita-service.db", data / "rclone.conf", tmp_path / "nowork", NOW)
    assert result.files == ["kita-service.db"]
    assert result.warnings == [f"{data / 'rclone.conf'} not found: rclone.conf not backed up"]
    result = backup(dest, data / "kita-service.db", None, data / "work", NOW + timedelta(1))
    assert result.warnings == ["RCLONE_CONFIG not set: rclone.conf not backed up"]


def _env(data: Path) -> dict[str, str]:
    return {
        "KITA_DB": str(data / "kita-service.db"),
        "KITA_WORK_DIR": str(data / "work"),
        "RCLONE_CONFIG": str(data / "rclone.conf"),
    }


def test_cli_backup(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dest = tmp_path / "backups"
    clock = FixedClock(NOW)
    for day in range(3):
        clock.set(NOW + timedelta(days=day))
        assert main(["backup", str(dest), "--keep", "2"], _env(data), clock=clock) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-2] == (
        f"Backed up to {dest / '2026-12-17T223000Z'}: kita-service.db, rclone.conf, work/notes/"
    )
    assert out[-1] == "Removed old backup 2026-12-15T223000Z"
    assert [p.name for p in backups(dest)] == ["2026-12-16T223000Z", "2026-12-17T223000Z"]


def test_cli_backup_default_keep(data: Path, tmp_path: Path) -> None:
    dest = tmp_path / "backups"
    clock = FixedClock(NOW)
    for day in range(16):
        clock.set(NOW + timedelta(days=day))
        assert main(["backup", str(dest)], _env(data), clock=clock) == 0
    assert len(backups(dest)) == 14


def test_cli_backup_needs_no_config(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    env = {**_env(data), "KITA_CONFIG": str(tmp_path / "missing.toml")}
    assert main(["backup", str(tmp_path / "b")], env, clock=FixedClock(NOW)) == 0


def test_cli_backup_missing_db(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"KITA_DB": str(tmp_path / "none.db")}
    assert main(["backup", str(tmp_path / "b")], env, clock=FixedClock(NOW)) == 1
    assert "state database" in capsys.readouterr().err
    assert not (tmp_path / "none.db").exists()


def test_cli_backup_warns(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"KITA_DB": str(data / "kita-service.db"), "KITA_WORK_DIR": str(data / "work")}
    assert main(["backup", str(tmp_path / "b")], env, clock=FixedClock(NOW)) == 0
    err = capsys.readouterr().err
    assert "warning: RCLONE_CONFIG not set" in err


@pytest.mark.parametrize("keep", ["0", "-3", "x"])
def test_cli_backup_bad_keep(tmp_path: Path, keep: str) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["backup", str(tmp_path), "--keep", keep], {}, clock=FixedClock(NOW))
    assert exc.value.code == 2
