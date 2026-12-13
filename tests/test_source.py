import hashlib
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeSource

from kita_service.source import (
    RcloneSource,
    RemoteFile,
    SourceError,
    SourceMissing,
    parse_lsjson,
    remote_root,
    select_candidates,
    sha256_file,
)

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 14, 18, 0, tzinfo=BERLIN)

# Real `rclone lsjson --files-only` output: nanosecond timestamps, mixed offsets.
LSJSON = """[
{"Path":"Wochenplan KW50.pdf","Name":"Wochenplan KW50.pdf","Size":123456,
 "MimeType":"application/pdf","ModTime":"2026-12-11T09:15:57.034468261+01:00","IsDir":false},
{"Path":"notes.txt","Name":"notes.txt","Size":12,"MimeType":"text/plain",
 "ModTime":"2026-12-10T08:00:00Z","IsDir":false}
]"""


def rf(name: str, mod_time: datetime, size: int = 1) -> RemoteFile:
    return RemoteFile(name=name, path=name, size=size, mod_time=mod_time)


class FakeRunner:
    """Records rclone command lines; answers with `stdout`, or raises `error`."""

    def __init__(self, stdout: str = "[]", error: BaseException | None = None) -> None:
        self.stdout = stdout
        self.error = error
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(cmd, 0, stdout=self.stdout, stderr="")


# --- selection -------------------------------------------------------------------------------


def test_no_match() -> None:
    listing = [rf("notes.txt", NOW), rf("scan.jpg", NOW)]
    with pytest.raises(SourceMissing, match=r"\*\.pdf"):
        select_candidates(listing, NOW, "*.pdf", 7)


def test_empty_listing() -> None:
    with pytest.raises(SourceMissing):
        select_candidates([], NOW, "*.pdf", 7)


def test_several_matches_oldest_first() -> None:
    a = rf("b.pdf", NOW - timedelta(days=1))
    b = rf("a.pdf", NOW - timedelta(days=3))
    c = rf("c.pdf", NOW - timedelta(hours=1))
    assert select_candidates([a, b, c], NOW, "*.pdf", 7) == [b, a, c]


def test_same_time_ordered_by_name() -> None:
    t = NOW - timedelta(days=1)
    chosen = select_candidates([rf("z.pdf", t), rf("a.pdf", t)], NOW, "*.pdf", 7)
    assert [f.name for f in chosen] == ["a.pdf", "z.pdf"]


@pytest.mark.parametrize("name", ["Plan.PDF", "plan.pdf", "PLAN.Pdf"])
def test_pattern_ignores_case(name: str) -> None:
    assert select_candidates([rf(name, NOW)], NOW, "*.pdf", 7)[0].name == name


def test_pattern_case_in_config_ignored_too() -> None:
    assert select_candidates([rf("wochenplan_kw50.pdf", NOW)], NOW, "Wochenplan_*.PDF", 7)


def test_pattern_other_glob() -> None:
    listing = [rf("Wochenplan_KW50.pdf", NOW), rf("Speiseplan.pdf", NOW)]
    assert [f.name for f in select_candidates(listing, NOW, "Wochenplan_*", 7)] == [
        "Wochenplan_KW50.pdf"
    ]


def test_too_old_ignored() -> None:
    old = rf("old.pdf", NOW - timedelta(days=7, seconds=1))
    edge = rf("edge.pdf", NOW - timedelta(days=7))
    assert select_candidates([old, edge], NOW, "*.pdf", 7) == [edge]


def test_only_old_files_is_missing() -> None:
    with pytest.raises(SourceMissing, match="last 7 day"):
        select_candidates([rf("old.pdf", NOW - timedelta(days=30))], NOW, "*.pdf", 7)


def test_max_age_zero_means_no_limit() -> None:
    ancient = rf("ancient.pdf", datetime(2019, 1, 1, tzinfo=UTC))
    assert select_candidates([ancient], NOW, "*.pdf", 0) == [ancient]


def test_age_compares_instants_across_timezones() -> None:
    # Just after midnight in Berlin is still the previous day in UTC; the age is a duration, so
    # a file modified 23:30 UTC (00:30 Berlin) seven days ago is exactly on the edge.
    now = datetime(2026, 12, 15, 0, 30, tzinfo=BERLIN)
    edge = rf("edge.pdf", datetime(2026, 12, 7, 23, 30, tzinfo=UTC))
    older = rf("older.pdf", datetime(2026, 12, 7, 23, 29, tzinfo=UTC))
    assert select_candidates([edge, older], now, "*.pdf", 7) == [edge]


def test_future_mod_time_counts() -> None:
    # A remote clock ahead of ours must not hide a file.
    future = rf("future.pdf", NOW + timedelta(hours=2))
    assert select_candidates([future], NOW, "*.pdf", 7) == [future]


def test_naive_now_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        select_candidates([rf("a.pdf", NOW)], datetime(2026, 12, 14), "*.pdf", 7)  # noqa: DTZ001


# --- lsjson parsing --------------------------------------------------------------------------


def test_parse_lsjson_fixture() -> None:
    files = parse_lsjson(LSJSON)
    assert files[0] == RemoteFile(
        name="Wochenplan KW50.pdf",
        path="Wochenplan KW50.pdf",
        size=123456,
        mod_time=datetime(2026, 12, 11, 8, 15, 57, 34468, tzinfo=UTC),
    )
    assert files[1].mod_time == datetime(2026, 12, 10, 8, 0, tzinfo=UTC)


def test_parse_lsjson_skips_dirs_and_prefixes_folder() -> None:
    out = (
        '[{"Path":"x","Name":"x","Size":-1,"ModTime":"2026-12-11T09:00:00Z","IsDir":true},'
        '{"Path":"a.pdf","Name":"a.pdf","Size":3,"ModTime":"2026-12-11T09:00:00Z","IsDir":false}]'
    )
    files = parse_lsjson(out, "2026/")
    assert [f.path for f in files] == ["2026/a.pdf"]


@pytest.mark.parametrize(
    "output",
    ["not json", '[{"Name":"a.pdf"}]', '[{"Path":"a","Name":"a","Size":1,"ModTime":"yesterday"}]'],
)
def test_parse_lsjson_garbage(output: str) -> None:
    with pytest.raises(SourceError, match="lsjson"):
        parse_lsjson(output)


# --- rclone command lines --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("remote", "path", "root"),
    [
        ("pcloud:", "Kita/Plan", "pcloud:Kita/Plan"),
        ("pcloud:", "/Kita/Plan/", "pcloud:Kita/Plan"),
        ("pcloud:", "", "pcloud:"),
        ("pcloud:base", "Kita", "pcloud:base/Kita"),
    ],
)
def test_remote_root(remote: str, path: str, root: str) -> None:
    assert remote_root(remote, path) == root


def test_list_command() -> None:
    runner = FakeRunner(LSJSON)
    files = RcloneSource("pcloud:", "Kita/Plan", runner).list()
    assert runner.calls == [["rclone", "lsjson", "--files-only", "pcloud:Kita/Plan"]]
    assert len(files) == 2


def test_list_subfolder_command() -> None:
    runner = FakeRunner()
    RcloneSource("pcloud:", "Kita", runner).list("2026")
    assert runner.calls[0][-1] == "pcloud:Kita/2026"


def test_copy_command(tmp_path: Path) -> None:
    runner = FakeRunner()
    remote_file = rf("Wochenplan KW50.pdf", NOW)
    local = RcloneSource("pcloud:", "Kita/Plan", runner).copy(remote_file, tmp_path / "work")
    assert local == tmp_path / "work" / "Wochenplan KW50.pdf"
    assert runner.calls == [
        ["rclone", "copyto", "pcloud:Kita/Plan/Wochenplan KW50.pdf", str(local)]
    ]
    assert (tmp_path / "work").is_dir()


def test_copy_never_leaves_dest_dir(tmp_path: Path) -> None:
    runner = FakeRunner()
    remote_file = RemoteFile(name="../evil.pdf", path="../evil.pdf", size=1, mod_time=NOW)
    local = RcloneSource("pcloud:", "", runner).copy(remote_file, tmp_path)
    assert local == tmp_path / "evil.pdf"


def test_rclone_failure_shows_stderr() -> None:
    error = subprocess.CalledProcessError(3, ["rclone"], stderr="ERROR : directory not found\n")
    with pytest.raises(SourceError, match="list: rclone failed with exit code 3: ERROR : dir"):
        RcloneSource("pcloud:", "Kita", FakeRunner(error=error)).list()


def test_rclone_failure_stderr_truncated() -> None:
    error = subprocess.CalledProcessError(1, ["rclone"], stderr="x" * 5000)
    with pytest.raises(SourceError) as e:
        RcloneSource("pcloud:", "", FakeRunner(error=error)).copy(rf("a.pdf", NOW), Path("."))
    assert len(str(e.value)) < 600
    assert str(e.value).startswith("fetch:")


def test_rclone_missing() -> None:
    with pytest.raises(SourceError, match="rclone not found"):
        RcloneSource("pcloud:", "", FakeRunner(error=FileNotFoundError())).list()


# --- fake source and hashing -----------------------------------------------------------------


def test_fake_source_round_trip(tmp_path: Path) -> None:
    source = FakeSource()
    remote_file = source.add("a.pdf", NOW, b"hello")
    assert source.list() == [remote_file]
    local = source.copy(remote_file, tmp_path)
    assert local.read_bytes() == b"hello"
    assert source.copied == [remote_file]


def test_sha256_file(tmp_path: Path) -> None:
    path = tmp_path / "a.pdf"
    data = b"%PDF-1.4" * 50_000
    path.write_bytes(data)
    assert sha256_file(path) == hashlib.sha256(data).hexdigest()


# --- upload ----------------------------------------------------------------------------------


def test_upload_command(tmp_path: Path) -> None:
    local = tmp_path / "Wochenplan.pdf"
    local.write_bytes(b"%PDF upload")
    runner = FakeRunner()
    uploaded = RcloneSource("pcloud:", "Kita/Plan", runner).upload(
        local, "2026-KW51_Wochenplan.pdf"
    )
    assert runner.calls == [
        [
            "rclone",
            "copyto",
            "--immutable",
            str(local),
            "pcloud:Kita/Plan/2026-KW51_Wochenplan.pdf",
        ]
    ]
    assert uploaded.path == uploaded.name == "2026-KW51_Wochenplan.pdf"
    assert uploaded.size == len(b"%PDF upload")
    assert uploaded.mod_time.tzinfo is UTC


@pytest.mark.parametrize("path", ["", "../x.pdf", "a/../x.pdf", "/"])
def test_upload_refuses_unusable_path(tmp_path: Path, path: str) -> None:
    runner = FakeRunner()
    with pytest.raises(SourceError, match="upload: unusable remote path"):
        RcloneSource("pcloud:", "", runner).upload(tmp_path / "a.pdf", path)
    assert runner.calls == []


def test_upload_failure_names_the_step(tmp_path: Path) -> None:
    error = subprocess.CalledProcessError(1, ["rclone"], stderr="ERROR : can't copy: exists\n")
    with pytest.raises(SourceError, match="upload: rclone failed with exit code 1: ERROR"):
        RcloneSource("pcloud:", "", FakeRunner(error=error)).upload(tmp_path / "a.pdf", "a.pdf")


EXISTS_LSJSON = """[
{"Path":"2026-KW51_Wochenplan.pdf","Name":"2026-KW51_Wochenplan.pdf","Size":1,
 "ModTime":"2026-12-14T09:00:00Z","IsDir":false},
{"Path":"Archiv","Name":"Archiv","Size":-1,"ModTime":"2026-12-14T09:00:00Z","IsDir":true}
]"""


def test_exists_command() -> None:
    runner = FakeRunner(EXISTS_LSJSON)
    source = RcloneSource("pcloud:", "Kita", runner)
    assert source.exists("2026-KW51_Wochenplan.pdf")
    assert source.exists("2026-kw51_wochenplan.PDF")  # case is ignored
    assert source.exists("Archiv")  # a folder blocks the name too
    assert not source.exists("2026-KW51_Wochenplan_2.pdf")
    assert runner.calls[0] == ["rclone", "lsjson", "pcloud:Kita"]
    source.exists("2026/a.pdf")
    assert runner.calls[-1] == ["rclone", "lsjson", "pcloud:Kita/2026"]


def test_exists_missing_folder_is_false() -> None:
    error = subprocess.CalledProcessError(3, ["rclone"], stderr="ERROR : directory not found\n")
    assert not RcloneSource("pcloud:", "Kita", FakeRunner(error=error)).exists("a.pdf")


def test_exists_other_failure_raises() -> None:
    error = subprocess.CalledProcessError(1, ["rclone"], stderr="ERROR : network down\n")
    with pytest.raises(SourceError, match="upload: rclone failed with exit code 1"):
        RcloneSource("pcloud:", "Kita", FakeRunner(error=error)).exists("a.pdf")


def test_exists_bad_output() -> None:
    with pytest.raises(SourceError, match="upload: cannot parse"):
        RcloneSource("pcloud:", "Kita", FakeRunner("not json")).exists("a.pdf")


def test_fake_source_upload_is_listed(tmp_path: Path) -> None:
    local = tmp_path / "a.pdf"
    local.write_bytes(b"data")
    source = FakeSource(upload_time=NOW)
    uploaded = source.upload(local, "b.pdf")
    assert source.list() == [uploaded]
    assert uploaded.mod_time == NOW
    assert source.exists("B.pdf")
    with pytest.raises(SourceError):
        source.upload(local, "b.pdf")
