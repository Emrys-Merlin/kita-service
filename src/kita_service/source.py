"""The PDF source: list, fetch and upload files on an rclone remote, and pick the candidates.

`rclone` is behind the `Source` interface; the selection is a pure function of the listing and
the time, so both are testable without rclone or the network.
"""

import fnmatch
import hashlib
import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Protocol, overload

from kita_service.clock import to_utc

STDERR_LIMIT = 500


class SourceError(Exception):
    """Listing, fetching or uploading failed; the message names the step."""


class SourceMissing(Exception):
    """No file on the remote matches the selection."""


@dataclass(frozen=True)
class RemoteFile:
    """A file on the remote. `path` is relative to the base folder (`KITA_RCLONE_PATH`)."""

    name: str
    path: str
    size: int
    mod_time: datetime


# Aliases: inside the classes below, `list` is the method's name, not the builtin.
RemoteFiles = list[RemoteFile]
Command = list[str]


class Source(Protocol):
    def list(self, folder: str = "") -> RemoteFiles:
        """The files (not folders) directly in `folder`, relative to the base folder."""
        ...

    def copy(self, remote_file: RemoteFile, dest_dir: Path) -> Path:
        """Copy `remote_file` into `dest_dir` under its own name; the local path."""
        ...

    def upload(self, local: Path, remote_path: str) -> RemoteFile:
        """Copy the local file to `remote_path` (relative to the base folder); never overwrites
        a different file. The uploaded file, with the local file's size and modification time."""
        ...

    def exists(self, remote_path: str) -> bool:
        """Whether a file or folder `remote_path` (relative to the base folder) exists, ignoring
        upper/lower case, so a name that differs only in case is never overwritten."""
        ...


Runner = Callable[[Command], subprocess.CompletedProcess[str]]

# rclone's exit code for "directory not found".
EXIT_DIRECTORY_NOT_FOUND = 3


def _run(cmd: Command) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=True, capture_output=True, text=True)


def remote_root(remote: str, path: str) -> str:
    """rclone's address of the base folder: `pcloud:` + `Kita/Plan` -> `pcloud:Kita/Plan`."""
    path = path.strip("/")
    if not path:
        return remote
    sep = "" if remote.endswith((":", "/")) else "/"
    return f"{remote}{sep}{path}"


def _join(root: str, rel: str) -> str:
    rel = rel.strip("/")
    if not rel:
        return root
    sep = "" if root.endswith((":", "/")) else "/"
    return f"{root}{sep}{rel}"


def local_name(remote_file: RemoteFile) -> str:
    """The file's name without any folder part, so a copy never leaves `dest_dir`."""
    name = PurePosixPath(remote_file.name).name
    if name in {"", ".", ".."}:
        raise SourceError(f"fetch: unusable file name {remote_file.name!r}")
    return name


def parse_lsjson(output: str, folder: str = "") -> list[RemoteFile]:
    """Parse `rclone lsjson` output; directory entries are skipped."""
    try:
        entries = json.loads(output)
        files = []
        for entry in entries:
            if entry.get("IsDir"):
                continue
            files.append(
                RemoteFile(
                    name=entry["Name"],
                    path=str(PurePosixPath(folder.strip("/"), entry["Path"])),
                    size=int(entry["Size"]),
                    mod_time=to_utc(datetime.fromisoformat(entry["ModTime"])),
                )
            )
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"list: cannot parse rclone lsjson output: {e}") from e
    return files


class RcloneSource:
    """A folder on an rclone remote, through the `rclone` binary."""

    def __init__(self, remote: str, path: str, runner: Runner = _run) -> None:
        self.root = remote_root(remote, path)
        self._runner = runner

    def list(self, folder: str = "") -> RemoteFiles:
        cmd = ["rclone", "lsjson", "--files-only", _join(self.root, folder)]
        result = self._call("list", cmd)
        return parse_lsjson(result.stdout, folder)

    def copy(self, remote_file: RemoteFile, dest_dir: Path) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        local = dest_dir / local_name(remote_file)
        self._call("fetch", ["rclone", "copyto", _join(self.root, remote_file.path), str(local)])
        return local

    def upload(self, local: Path, remote_path: str) -> RemoteFile:
        path = _plain_path(remote_path)
        # --immutable: rclone fails instead of replacing a file that is already there.
        self._call(
            "upload", ["rclone", "copyto", "--immutable", str(local), _join(self.root, path)]
        )
        return uploaded_file(local, path)

    def exists(self, remote_path: str) -> bool:
        path = PurePosixPath(_plain_path(remote_path))
        folder = "" if str(path.parent) == "." else str(path.parent)
        # Files and folders: a folder of that name blocks the name as well.
        cmd = ["rclone", "lsjson", _join(self.root, folder)]
        result = self._call("upload", cmd, folder_may_be_missing=True)
        if result is None:
            return False  # the folder does not exist yet, so neither does the file
        try:
            names = {str(entry["Name"]).casefold() for entry in json.loads(result.stdout)}
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"upload: cannot parse rclone lsjson output: {e}") from e
        return path.name.casefold() in names

    @overload
    def _call(self, step: str, cmd: Command) -> subprocess.CompletedProcess[str]: ...

    @overload
    def _call(
        self, step: str, cmd: Command, *, folder_may_be_missing: bool
    ) -> subprocess.CompletedProcess[str] | None: ...

    def _call(
        self, step: str, cmd: Command, *, folder_may_be_missing: bool = False
    ) -> subprocess.CompletedProcess[str] | None:
        """Run `cmd`. With `folder_may_be_missing`, rclone's "directory not found" is None."""
        try:
            return self._runner(cmd)
        except FileNotFoundError:
            raise SourceError(f"{step}: rclone not found (install rclone)") from None
        except subprocess.CalledProcessError as e:
            if folder_may_be_missing and e.returncode == EXIT_DIRECTORY_NOT_FOUND:
                return None
            # Only rclone's own message: the command line is not repeated, the env never is.
            stderr = (e.stderr or "").strip()[-STDERR_LIMIT:]
            raise SourceError(
                f"{step}: rclone failed with exit code {e.returncode}: {stderr}"
            ) from e


def _plain_path(remote_path: str) -> str:
    """`remote_path` without leading or trailing `/`; `SourceError` for `..` or an empty path."""
    path = remote_path.strip("/")
    parts = path.split("/")
    if not path or any(part in {"", ".", ".."} for part in parts):
        raise SourceError(f"upload: unusable remote path {remote_path!r}")
    return path


def uploaded_file(local: Path, remote_path: str) -> RemoteFile:
    """The remote file an upload of `local` to `remote_path` gives: rclone keeps the local file's
    size and modification time."""
    stat = local.stat()
    return RemoteFile(
        name=PurePosixPath(remote_path).name,
        path=remote_path,
        size=stat.st_size,
        mod_time=datetime.fromtimestamp(stat.st_mtime, UTC),
    )


def matches_pattern(name: str, pattern: str) -> bool:
    """Whether the file name matches the glob `pattern` (`source.pattern`), ignoring case."""
    return fnmatch.fnmatchcase(name.casefold(), pattern.casefold())


def select_candidates(
    listing: Sequence[RemoteFile], now: datetime, pattern: str, max_age_days: int
) -> list[RemoteFile]:
    """The files a run considers, oldest first (ties by name).

    A file qualifies if its name matches the glob `pattern` (ignoring case) and it was modified
    at most `max_age_days` days before `now` (0: no age limit). Which of them are new — not seen
    by an earlier run — is the state database's job. Raises `SourceMissing` if none qualifies.
    """
    cutoff = to_utc(now) - timedelta(days=max_age_days) if max_age_days else None
    chosen = [
        f
        for f in listing
        if matches_pattern(f.name, pattern) and (cutoff is None or to_utc(f.mod_time) >= cutoff)
    ]
    if not chosen:
        age = f" modified in the last {max_age_days} day(s)" if max_age_days else ""
        raise SourceMissing(f"no file matching {pattern!r}{age} on the remote")
    return sorted(chosen, key=lambda f: (f.mod_time, f.name))


def sha256_file(path: Path) -> str:
    """The hex SHA-256 of the file: its identity in the state database, whatever the remote."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "RcloneSource",
    "RemoteFile",
    "RemoteFiles",
    "Source",
    "SourceError",
    "SourceMissing",
    "matches_pattern",
    "parse_lsjson",
    "remote_root",
    "select_candidates",
    "sha256_file",
    "uploaded_file",
]
