"""Test doubles: no pdftoppm, no rclone, no network."""

from datetime import datetime
from pathlib import Path

from kita_service.source import RemoteFile, RemoteFiles


def tiny_jpeg(width: int = 1240, height: int = 1754, padding: int = 0) -> bytes:
    """Just enough of a JPEG for `jpeg_size`: SOI, an APP0 segment, a baseline SOF0 header, EOI.

    `padding` extra bytes, as comment segments, make the file bigger without changing its size
    in pixels.
    """
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = (
        b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2)
        + width.to_bytes(2)
        + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    comments = b""
    while padding > 0:
        chunk = min(padding, 65533)
        comments += b"\xff\xfe" + (chunk + 2).to_bytes(2) + b"\x00" * chunk
        padding -= chunk
    return b"\xff\xd8" + app0 + comments + sof0 + b"\xff\xd9"


class FakeRenderer:
    """Writes `pages` tiny JPEG files (A4 at 150 dpi by default) and records its calls."""

    def __init__(self, pages: int = 3, image: bytes | None = None) -> None:
        self.pages = pages
        self.image = tiny_jpeg() if image is None else image
        self.calls: list[tuple[Path, Path, int, int]] = []

    def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
        self.calls.append((pdf, out_dir, dpi, jpeg_quality))
        files = []
        for n in range(1, self.pages + 1):
            path = out_dir / f"page-{n}.jpg"
            path.write_bytes(self.image)
            files.append(path)
        return files


class FakeSource:
    """An in-memory remote folder: a listing plus file bytes. Records what was copied."""

    def __init__(self, files: dict[RemoteFile, bytes] | None = None) -> None:
        self.files = dict(files or {})
        self.copied: list[RemoteFile] = []

    def add(self, name: str, mod_time: datetime, data: bytes = b"%PDF-1.4 fake") -> RemoteFile:
        remote_file = RemoteFile(name=name, path=name, size=len(data), mod_time=mod_time)
        self.files[remote_file] = data
        return remote_file

    def list(self, folder: str = "") -> RemoteFiles:
        prefix = f"{folder.strip('/')}/" if folder.strip("/") else ""
        return [
            f for f in self.files if f.path.startswith(prefix) and "/" not in f.path[len(prefix) :]
        ]

    def copy(self, remote_file: RemoteFile, dest_dir: Path) -> Path:
        self.copied.append(remote_file)
        dest_dir.mkdir(parents=True, exist_ok=True)
        local = dest_dir / remote_file.name
        local.write_bytes(self.files[remote_file])
        return local
