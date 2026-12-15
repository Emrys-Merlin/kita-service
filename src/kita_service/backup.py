"""Backups of what kita-service cannot rebuild: the state database, `rclone.conf` and the PDF
copies of open questions for a note.

`backup` writes one folder per run into a backup folder, named after the moment in UTC
(`2026-12-15T223000Z`), laid out like the data volume of the container image:

- `kita-service.db`: a consistent snapshot of the live database, taken with SQLite's online
  backup (never a plain copy of the file, which could catch a write halfway) and checked with
  `PRAGMA integrity_check`;
- `rclone.conf`: a copy of rclone's config file, with the pCloud token;
- `work/notes/`: the PDF copies the open questions for a note refer to.

The folder is written under a hidden name first and renamed when it is complete, so a backup
that failed halfway never counts as one. Then only the newest `keep` backups are kept. The
folders are readable by their owner only (mode 700, files 600): `rclone.conf` holds a token.
"""

import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from kita_service.clock import to_utc
from kita_service.notes import NOTES

DEFAULT_KEEP = 14
NAME_FORMAT = "%Y-%m-%dT%H%M%SZ"
NAME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{6}Z")
PARTIAL_SUFFIX = ".partial"
DIR_MODE = 0o700
FILE_MODE = 0o600


class BackupError(Exception):
    """The backup could not be written."""


@dataclass(frozen=True, slots=True)
class BackupResult:
    folder: Path
    """The new backup."""
    files: list[str] = field(default_factory=list)
    """What it holds, relative to `folder`: the database, `rclone.conf`, the notes folder."""
    warnings: list[str] = field(default_factory=list)
    """What was not backed up, and why."""
    removed: list[Path] = field(default_factory=list)
    """Older backups removed to keep only the newest `keep`."""


def backup(
    dest: Path,
    db: Path,
    rclone_config: Path | None,
    work_dir: Path,
    now: datetime,
    keep: int = DEFAULT_KEEP,
) -> BackupResult:
    """Back up `db`, `rclone_config` and the notes in `work_dir` into a new folder in `dest`
    named after `now`, then remove all but the newest `keep` backups in `dest`."""
    if keep < 1:
        raise ValueError(f"keep must be at least 1, got {keep}")
    if not db.is_file():
        raise BackupError(f"state database {db} not found")
    name = to_utc(now).strftime(NAME_FORMAT)
    final = dest / name
    if final.exists():
        raise BackupError(f"backup {final} already exists")
    _make_dir(dest, parents=True)
    _remove_partials(dest)
    partial = dest / f".{name}{PARTIAL_SUFFIX}"
    files: list[str] = []
    warnings: list[str] = []
    try:
        _make_dir(partial)
        snapshot_database(db, partial / db.name)
        files.append(db.name)
        if rclone_config is None:
            warnings.append("RCLONE_CONFIG not set: rclone.conf not backed up")
        elif not rclone_config.is_file():
            warnings.append(f"{rclone_config} not found: rclone.conf not backed up")
        else:
            target = partial / rclone_config.name
            shutil.copyfile(rclone_config, target)
            target.chmod(FILE_MODE)
            files.append(rclone_config.name)
        notes = work_dir / NOTES
        if notes.is_dir():
            target = partial / work_dir.name / NOTES
            _make_dir(target.parent)
            shutil.copytree(notes, target)
            _make_private(target)
            files.append(f"{work_dir.name}/{NOTES}/")
        partial.rename(final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return BackupResult(final, files, warnings, prune(dest, keep))


def snapshot_database(source: Path, target: Path) -> None:
    """Copy the SQLite database `source` to the new file `target` with the online backup API,
    while other connections may be writing to it, and check the copy's integrity.

    `source` is opened read-only, so it is never changed or created. The backup copies all pages
    in one step under a read lock: the snapshot is one committed state of the database.
    """
    try:
        src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        target.chmod(FILE_MODE)
        check = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True)
        try:
            result = [row[0] for row in check.execute("PRAGMA integrity_check")]
        finally:
            check.close()
    except sqlite3.Error as e:
        raise BackupError(f"state database {source}: {e}") from e
    if result != ["ok"]:
        raise BackupError(f"snapshot of {source} failed the integrity check: {'; '.join(result)}")


def backups(dest: Path) -> list[Path]:
    """The backups in `dest`, oldest first. Anything not named like one is not a backup."""
    if not dest.is_dir():
        return []
    return sorted(p for p in dest.iterdir() if p.is_dir() and NAME.fullmatch(p.name))


def prune(dest: Path, keep: int) -> list[Path]:
    """Remove all but the newest `keep` backups in `dest`; the removed ones, oldest first."""
    if keep < 1:
        raise ValueError(f"keep must be at least 1, got {keep}")
    old = backups(dest)[:-keep]
    for folder in old:
        shutil.rmtree(folder)
    return old


def _make_dir(path: Path, *, parents: bool = False) -> None:
    """Create `path` (if missing) readable by its owner only. An existing backup folder is made
    private too, so backups never sit in a folder that others can read."""
    path.mkdir(mode=DIR_MODE, parents=parents, exist_ok=True)
    path.chmod(DIR_MODE)


def _make_private(root: Path) -> None:
    for folder, _dirs, names in root.walk():
        folder.chmod(DIR_MODE)
        for name in names:
            (folder / name).chmod(FILE_MODE)


def _remove_partials(dest: Path) -> None:
    """Remove what a backup that was killed halfway left behind."""
    for path in dest.iterdir():
        if path.name.startswith(".") and path.name.endswith(PARTIAL_SUFFIX):
            stem = path.name[1 : -len(PARTIAL_SUFFIX)]
            if NAME.fullmatch(stem) and path.is_dir():
                shutil.rmtree(path)


__all__ = [
    "DEFAULT_KEEP",
    "BackupError",
    "BackupResult",
    "backup",
    "backups",
    "prune",
    "snapshot_database",
]
