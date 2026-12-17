import hashlib
import io
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeRenderer, FakeSource, tiny_jpeg
from PIL import Image

from kita_service import pipeline
from kita_service.cli import main
from kita_service.clock import FixedClock
from kita_service.config import BOT_TEXTS, DEFAULT_BOT_HELP
from kita_service.render import RenderError
from kita_service.source import RcloneSource, RemoteFiles, SourceError
from kita_service.telegram import FakeTelegramClient, TelegramError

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


TOKEN = "123456:SECRET-token_value"
TELEGRAM_ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "987654321"}


@pytest.mark.parametrize(
    ("env", "missing"),
    [
        ({}, "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID not set"),
        ({"TELEGRAM_CHAT_ID": "1"}, "TELEGRAM_BOT_TOKEN not set"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN}, "TELEGRAM_CHAT_ID not set"),
    ],
)
def test_send_needs_telegram_env(
    env: dict[str, str], missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    renderer, telegram = FakeRenderer(), FakeTelegramClient()
    code = main(["once", "--pdf", "in.pdf"], env, renderer, None, CLOCK, telegram)
    assert code == 2
    err = capsys.readouterr().err
    assert missing in err
    assert TOKEN not in err
    assert renderer.calls == []
    assert telegram.calls == []


def test_send_bad_token_not_echoed(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"TELEGRAM_BOT_TOKEN": "not a token", "TELEGRAM_CHAT_ID": "1"}
    assert main(["once", "--pdf", "in.pdf"], env, FakeRenderer()) == 2
    err = capsys.readouterr().err
    assert "does not look like a bot token" in err
    assert "not a token" not in err


def test_send_local_pdf(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    env = {**TELEGRAM_ENV, "KITA_WORK_DIR": str(workdir / "work")}
    assert main(["once", "--pdf", "in.pdf"], env, FakeRenderer(11), None, CLOCK, telegram) == 0
    pages = workdir / "work" / "pages"
    assert [(c.method, len(c.files)) for c in telegram.calls] == [
        ("sendMediaGroup", 6),
        ("sendMediaGroup", 5),
        ("sendDocument", 1),
    ]
    assert telegram.calls[0].files[0] == pages / "page-1.jpg"
    assert telegram.calls[2].files == (Path("in.pdf"),)
    assert all(c.chat_id == "987654321" for c in telegram.calls)
    # The rendered message is the caption of the very first item only.
    assert [c.caption for c in telegram.calls] == ["KW 51/2026", None, None]
    out = capsys.readouterr().out
    assert "Sent in.pdf: 12 message(s)" in out
    assert "Dry run" not in out
    assert (pages / "message.txt").read_text() == "KW 51/2026\n"
    assert not (pages / "plan.txt").exists()


def test_send_caption_from_template(workdir: Path) -> None:
    template = '"""{{ file_name }}: {{ pages }} Seiten\nKW {{ iso_week }}"""'
    (workdir / "config.toml").write_text(f"[message]\ntemplate = {template}\n")
    telegram = FakeTelegramClient()
    assert (
        main(["once", "--pdf", "in.pdf"], TELEGRAM_ENV, FakeRenderer(1), None, CLOCK, telegram) == 0
    )
    assert [(c.method, c.caption) for c in telegram.calls] == [
        ("sendPhoto", "in: 1 Seiten\nKW 51"),
        ("sendDocument", None),
    ]


def test_send_empty_message_means_no_caption(workdir: Path) -> None:
    (workdir / "config.toml").write_text('[message]\ntemplate = ""\n')
    telegram = FakeTelegramClient()
    assert (
        main(["once", "--pdf", "in.pdf"], TELEGRAM_ENV, FakeRenderer(2), None, CLOCK, telegram) == 0
    )
    assert [c.caption for c in telegram.calls] == [None, None]


def test_send_without_pdf(workdir: Path) -> None:
    (workdir / "config.toml").write_text("[telegram]\nsend_pdf = false\n")
    telegram = FakeTelegramClient()
    args = ["once", "--pdf", "in.pdf", "--out", "o"]
    assert main(args, TELEGRAM_ENV, FakeRenderer(1), None, CLOCK, telegram) == 0
    assert [c.method for c in telegram.calls] == ["sendPhoto"]
    assert telegram.calls[0].files == (Path("o/page-1.jpg"),)


def test_send_from_remote(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("b.pdf", NOW - timedelta(hours=1), b"%PDF b")
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    telegram = FakeTelegramClient()
    env = {**remote_env(workdir), **TELEGRAM_ENV}
    assert main(["once"], env, FakeRenderer(2), source, CLOCK, telegram) == 0
    assert [(c.method, c.files[-1].name) for c in telegram.calls] == [
        ("sendMediaGroup", "page-2.jpg"),
        ("sendDocument", "a.pdf"),
        ("sendMediaGroup", "page-2.jpg"),
        ("sendDocument", "b.pdf"),
    ]
    assert telegram.calls[0].files[0] == workdir / "work" / "pages" / "a" / "page-1.jpg"
    out = capsys.readouterr().out
    assert "2 file(s) on the remote" in out
    assert out.index("Sent a.pdf: 3 message(s)") < out.index("Sent b.pdf: 3 message(s)")


def test_send_too_large_second_file(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A page over Telegram's limits in the second file stops the run before that file's post;
    the first file's post is out and recorded, so the next run does not send it again."""
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"%PDF a")
    source.add("b.pdf", NOW - timedelta(hours=1), b"%PDF b")

    class BigSecond(FakeRenderer):
        big = True

        def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
            large = self.big and pdf.name == "b.pdf"
            self.image = tiny_jpeg(6000, 6000) if large else tiny_jpeg()
            return super().render(pdf, out_dir, dpi, jpeg_quality)

    telegram = FakeTelegramClient()
    env = {**remote_env(workdir), **TELEGRAM_ENV}
    renderer = BigSecond(2)
    assert main(["once"], env, renderer, source, CLOCK, telegram) == 1
    assert [c.method for c in telegram.calls] == ["sendMediaGroup", "sendDocument", "sendMessage"]
    assert [c.files[-1].name for c in telegram.calls[:2]] == ["page-2.jpg", "a.pdf"]
    err = capsys.readouterr().err
    assert "cannot send the post: page-1.jpg is 6000x6000 px" in err
    renderer.big = False
    assert main(["once"], env, renderer, source, CLOCK, telegram) == 0
    assert [c.files[-1].name for c in telegram.calls[3:]] == ["page-2.jpg", "b.pdf"]


def test_send_telegram_failure(capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    telegram.fail_on = "sendDocument"
    telegram.error = TelegramError("sendDocument", "Request Entity Too Large", 413)
    code = main(["once", "--pdf", "in.pdf"], TELEGRAM_ENV, FakeRenderer(3), None, CLOCK, telegram)
    assert code == 1
    assert [c.method for c in telegram.calls] == ["sendMediaGroup", "sendMessage"]
    assert telegram.calls[1].text == (
        "⚠️ kita-service: send failed — telegram sendDocument failed 413: Request Entity Too Large"
    )
    err = capsys.readouterr().err
    assert "send failed: telegram sendDocument failed 413: Request Entity Too Large" in err


def test_dry_run_writes_plan(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telegram = FakeTelegramClient()
    assert (
        main(["once", "--dry-run", "--pdf", "in.pdf"], {}, FakeRenderer(21), None, CLOCK, telegram)
        == 0
    )
    assert (workdir / "out" / "plan.txt").read_text() == (
        "album 1: pages 1-7, with caption\n"
        "album 2: pages 8-14\n"
        "album 3: pages 15-21\n"
        "document: in.pdf\n"
        "caption:\n"
        "  KW 51/2026\n"
    )
    assert (workdir / "out" / "message.txt").read_text() == "KW 51/2026\n"
    out = capsys.readouterr().out
    assert "Dry run: plan (out/plan.txt):\n  album 1: pages 1-7, with caption\n" in out
    assert telegram.calls == []


def test_dry_run_plan_per_remote_file(workdir: Path) -> None:
    (workdir / "config.toml").write_text("[telegram]\nsend_pdf = false\n")
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1))
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, CLOCK) == 0
    assert (workdir / "out" / "a" / "plan.txt").read_text() == (
        "photo: page 1, with caption\ncaption:\n  KW 51/2026\n"
    )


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
    assert "Source: files matching '*.pdf' in (KITA_RCLONE_REMOTE not set)" in out
    assert "Log level: INFO" in out
    assert (
        "Telegram: page images, then the PDF (left out if over 50.0 MB); "
        "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID not set" in out
    )


def test_check_config_telegram(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text("[telegram]\nsend_pdf = false\n")
    assert main(["check-config"], TELEGRAM_ENV) == 0
    out = capsys.readouterr().out
    assert "Telegram: page images only; bot and chat set" in out
    assert TOKEN not in out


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


@pytest.mark.parametrize("key", ["check_nothing_new", "check_started"])
@pytest.mark.parametrize("text", ["{{ note }}", "{% if %}"])
def test_check_config_bad_bot_answer(
    workdir: Path, capsys: pytest.CaptureFixture[str], key: str, text: str
) -> None:
    (workdir / "config.toml").write_text(f'[bot]\n{key} = "{text}"\n')
    assert main(["check-config"], {}) == 2
    assert f"bot.{key}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ('note_question = "{{ datum }}"', "bot.note_question"),
        ('note_reminder = "{% if %}"', "bot.note_reminder"),
        ('note_timeout = "6h"', "bot.note_timeout"),
    ],
)
def test_check_config_bad_note_settings(
    workdir: Path, capsys: pytest.CaptureFixture[str], toml: str, key: str
) -> None:
    (workdir / "config.toml").write_text(f"[bot]\n{toml}\n")
    assert main(["check-config"], {}) == 2
    assert key in capsys.readouterr().err


def test_check_config_note_line(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}) == 0
    assert (
        "the folder check asks for a note first, reminds after 6h, posts without one after 12h"
        in capsys.readouterr().out
    )
    (workdir / "config.toml").write_text("[bot]\nask_for_note = false\n")
    assert main(["check-config"], {}) == 0
    assert "the folder check posts without asking for a note" in capsys.readouterr().out


def test_bad_log_level(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {"KITA_LOG_LEVEL": "loud"}) == 2
    assert "KITA_LOG_LEVEL" in capsys.readouterr().err


def test_render_failure(capsys: pytest.CaptureFixture[str]) -> None:
    class Failing:
        def render(self, pdf: Path, out_dir: Path, dpi: int, jpeg_quality: int) -> list[Path]:
            raise RenderError("render: pdftoppm failed")

    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, Failing()) == 1
    assert "render: pdftoppm failed" in capsys.readouterr().err


NOW = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
CLOCK = FixedClock(NOW)


def remote_env(workdir: Path) -> dict[str, str]:
    return {
        "KITA_RCLONE_REMOTE": "pcloud:",
        "KITA_RCLONE_PATH": "Kita",
        "KITA_WORK_DIR": str(workdir / "work"),
    }


def test_dry_run_from_remote(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("old.pdf", NOW - timedelta(days=30))
    source.add("notes.txt", NOW)
    newer = source.add("KW50.pdf", NOW - timedelta(hours=1), b"second")
    older = source.add("Plan.PDF", NOW - timedelta(days=2), b"first")
    renderer = FakeRenderer(pages=2)
    code = main(["once", "--dry-run"], remote_env(workdir), renderer, source, CLOCK)
    assert code == 0
    out = capsys.readouterr().out
    assert source.copied == [older, newer]
    assert "Dry run: 2 file(s) on the remote" in out
    assert "Fetched Plan.PDF (5 bytes, modified 2026-12-12 18:00 CET)" in out
    assert f"sha256 {hashlib.sha256(b'first').hexdigest()}" in out
    assert f"sha256 {hashlib.sha256(b'second').hexdigest()}" in out
    assert out.index("Plan.PDF") < out.index("KW50.pdf")
    assert (workdir / "work" / "Plan.PDF").read_bytes() == b"first"
    assert (workdir / "out" / "Plan" / "page-2.jpg").is_file()
    assert (workdir / "out" / "KW50" / "page-1.jpg").is_file()
    assert [call[0] for call in renderer.calls] == [
        workdir / "work" / "Plan.PDF",
        workdir / "work" / "KW50.pdf",
    ]


def test_dry_run_reports_would_ask(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"a")
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, CLOCK) == 0
    out = capsys.readouterr().out
    assert "Dry run: a.pdf: would post" in out
    assert (
        "Dry run: a.pdf: would ask for a note first (in run's folder check; once posts without "
        "asking)" in out
    )
    (workdir / "config.toml").write_text("[bot]\nask_for_note = false\n")
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, CLOCK) == 0
    assert "would ask" not in capsys.readouterr().out


def test_once_never_asks(workdir: Path) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW - timedelta(days=1), b"a")
    telegram = FakeTelegramClient()
    env = {**remote_env(workdir), **TELEGRAM_ENV}
    assert main(["once"], env, FakeRenderer(1), source, CLOCK, telegram) == 0
    assert [(c.method, c.buttons) for c in telegram.calls] == [
        ("sendPhoto", ()),
        ("sendDocument", ()),
    ]


def test_dry_run_same_stem_gets_own_folder(workdir: Path) -> None:
    source = FakeSource()
    source.add("plan.pdf", NOW - timedelta(days=2))
    source.add("Plan.PDF", NOW - timedelta(days=1))
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, CLOCK) == 0
    assert (workdir / "out" / "plan" / "page-1.jpg").is_file()
    assert (workdir / "out" / "Plan-2" / "page-1.jpg").is_file()


def test_dry_run_nothing_on_remote(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = FakeSource()
    source.add("old.pdf", NOW - timedelta(days=15))
    renderer = FakeRenderer()
    assert main(["once", "--dry-run"], remote_env(workdir), renderer, source, CLOCK) == 0
    assert "Dry run: 0 file(s) on the remote\nDry run: nothing new\n" in capsys.readouterr().out
    assert renderer.calls == []


def test_dry_run_pdf_skips_remote(workdir: Path) -> None:
    source = FakeSource()
    source.add("a.pdf", NOW)
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, FakeRenderer(1), source, CLOCK) == 0
    assert source.copied == []
    assert (workdir / "out" / "page-1.jpg").is_file()


def test_dry_run_without_remote_env(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["once", "--dry-run"], {}, FakeRenderer(), None, CLOCK) == 2
    assert "KITA_RCLONE_REMOTE" in capsys.readouterr().err


def test_dry_run_rclone_failure(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class Broken(FakeSource):
        def list(self, folder: str = "") -> RemoteFiles:
            raise SourceError("list: rclone failed with exit code 3: directory not found")

    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(), Broken(), CLOCK) == 1
    assert "directory not found" in capsys.readouterr().err


def test_dry_run_real_rclone_source_with_fake_runner(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []
    lsjson = (
        '[{"Path":"a.pdf","Name":"a.pdf","Size":3,'
        '"ModTime":"2026-12-14T10:00:00.123456789Z","IsDir":false}]'
    )

    def runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1] == "copyto":
            Path(cmd[3]).write_bytes(b"pdf")
        return subprocess.CompletedProcess(cmd, 0, stdout=lsjson, stderr="")

    original = RcloneSource.__init__

    def init(self: RcloneSource, remote: str, path: str, runner_: object = None) -> None:
        original(self, remote, path, runner)

    monkeypatch.setattr(RcloneSource, "__init__", init)
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), None, CLOCK) == 0
    assert calls == [
        ["rclone", "lsjson", "--files-only", "pcloud:Kita"],
        ["rclone", "copyto", "pcloud:Kita/a.pdf", str(workdir / "work" / "a.pdf")],
    ]
    assert "modified 2026-12-14 11:00 CET" in capsys.readouterr().out


def test_check_config_source(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], remote_env(workdir), None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert (
        "Source: files matching '*.pdf' in pcloud:Kita, modified since 2026-11-30 18:00 CET "
        "(14 day(s))"
    ) in out


def test_check_config_source_any_age(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text("[source]\nmax_age_days = 0\n")
    assert main(["check-config"], remote_env(workdir), None, None, CLOCK) == 0
    assert "in pcloud:Kita, any age" in capsys.readouterr().out


def test_check_config_bad_source_rule(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[source]\nrule = "newest"\n')
    assert main(["check-config"], {}) == 2
    assert "source.rule" in capsys.readouterr().err


def test_utc_clock_ok(workdir: Path) -> None:
    source = FakeSource()
    source.add("a.pdf", datetime(2026, 12, 14, 12, tzinfo=UTC))
    clock = FixedClock(datetime(2026, 12, 14, 13, tzinfo=UTC))
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, clock) == 0


def test_dry_run_writes_message(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, FakeRenderer(2), None, CLOCK) == 0
    assert (workdir / "out" / "message.txt").read_text() == "KW 51/2026\n"
    assert "Message (out/message.txt):\n  KW 51/2026\n" in capsys.readouterr().out


def test_dry_run_message_variables(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text(
        '[message]\ntemplate = """\n{{ file_name }}: {{ pages }} Seiten\nStand {{ date }}\n"""\n'
    )
    clock = FixedClock(datetime(2026, 12, 13, 23, 30, tzinfo=UTC))
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, FakeRenderer(3), None, clock) == 0
    message = "in: 3 Seiten\nStand 14.12.2026"
    assert (workdir / "out" / "message.txt").read_text() == message + "\n"
    assert "  in: 3 Seiten\n  Stand 14.12.2026\n" in capsys.readouterr().out


def test_dry_run_message_per_remote_file(workdir: Path) -> None:
    (workdir / "config.toml").write_text('[message]\ntemplate = "{{ file_name }}"\n')
    source = FakeSource()
    source.add("Plan KW50.pdf", NOW - timedelta(days=2))
    source.add("Menü.pdf", NOW - timedelta(days=1))
    assert main(["once", "--dry-run"], remote_env(workdir), FakeRenderer(1), source, CLOCK) == 0
    assert (workdir / "out" / "Plan KW50" / "message.txt").read_text() == "Plan KW50\n"
    assert (workdir / "out" / "Menü" / "message.txt").read_text() == "Menü\n"


def test_dry_run_message_too_long(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Passes the load-time check (4 example pages), too long for a 6-page PDF.
    (workdir / "config.toml").write_text(
        """[message]\ntemplate = "{% if pages > 5 %}{{ 'x' * 1100 }}{% endif %}"\n"""
    )
    (workdir / "out").mkdir()
    (workdir / "out" / "message.txt").write_text("stale")
    args = ["once", "--dry-run", "--pdf", "in.pdf"]
    assert main(args, {}, FakeRenderer(6), None, CLOCK) == 1
    assert "message.template: the text is 1100 characters long" in capsys.readouterr().err
    assert not (workdir / "out" / "message.txt").exists()


def test_check_config_message_preview(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    assert "Message (example values):\n  KW 51/2026 Sommerfest\n" in capsys.readouterr().out


def test_check_config_message_preview_now(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text(
        '[message]\ntemplate = "{{ date }} {{ file_name }} {{ pages }}"\n'
    )
    clock = FixedClock(datetime(2027, 1, 1, 9, tzinfo=UTC))
    assert main(["check-config"], {}, None, None, clock) == 0
    assert "  01.01.2027 Wochenplan KW51 4\n" in capsys.readouterr().out


def test_check_config_empty_message(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[message]\ntemplate = ""\n')
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    assert "Message (example values):\n  (empty)\n" in capsys.readouterr().out


def test_check_config_text_previews(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert (
        "errors.template (example values):\n"
        "  ⚠️ kita-service: fetch failed — list: rclone failed with exit code 3: "
        "directory not found\n"
    ) in out
    assert "notices.nothing_new (example values):\n  Diese Woche keine neue PDF gefunden.\n" in out
    assert (
        "notices.pdf_too_large (example values):\n  Wochenplan KW51 ist 557.0 MB groß – Telegram "
        "erlaubt höchstens 50.0 MB. Der Beitrag wurde ohne PDF gesendet.\n"
    ) in out
    for key in BOT_TEXTS:
        assert f"bot.{key} (example values):\n" in out
    # The help text is printed in full, blank lines kept.
    help_text = "\n".join(f"  {line}" if line else "" for line in DEFAULT_BOT_HELP.splitlines())
    assert f"bot.help (example values):\n{help_text}\n" in out
    assert "bot.check_asked (example values):\n  2 neue Dateien gefunden." in out
    assert "bot.version (example values):\n  kita-service 1.4.0\n" in out
    assert "bot.note_question (example values):\n  Neue Datei: Wochenplan KW51 (4 Seiten)." in out
    assert "bot.note_reminder (example values):\n  " in out
    assert "in 6 Stunden gesendet.\n" in out
    assert "bot.check_started (example values):\n  Suche nach neuen Dateien …\n" in out


def test_check_config_empty_text_previews(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text(
        '[errors]\ntemplate = ""\n[notices]\nnothing_new = "{% if false %}x{% endif %}"\n'
        '[bot]\nreceived = ""\n'
    )
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert "errors.template (example values):\n  (empty)\n" in out
    assert "notices.nothing_new (example values):\n  (empty)\n" in out
    assert "bot.received (example values):\n  (empty)\n" in out


def test_check_config_bot_off_no_bot_texts(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text("[bot]\nenabled = false\n")
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert "bot." not in out
    assert "errors.template (example values):" in out
    assert "notices.nothing_new (example values):" in out


@pytest.mark.parametrize(
    ("template", "match"),
    [
        ("{{ date ", "message.template: template syntax error on line 1"),
        ("{{ datum }}", "message.template: unknown template variable(s) datum"),
        ("{{ note * 200 }}", "message.template: the text is 2000 characters long"),
    ],
)
def test_bad_message_template_exit_2(
    workdir: Path, template: str, match: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text(f"[message]\ntemplate = {template!r}\n")
    for args in (["check-config"], ["once", "--dry-run", "--pdf", "in.pdf"]):
        assert main(args, {}, FakeRenderer(1), None, CLOCK) == 2
        assert match in capsys.readouterr().err


def real_jpeg(color: str = "white") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (400, 600), color).save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


STAMP_ON = "[stamp]\nenabled = true\n"


def darkest(gray: Image.Image) -> int:
    low, _ = gray.getextrema()
    assert isinstance(low, int)
    return low


def test_stamp_off_leaves_pages_unchanged(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    image = real_jpeg()
    renderer = FakeRenderer(3, image=image)
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, renderer, None, CLOCK) == 0
    for n in (1, 2, 3):
        assert (workdir / "out" / f"page-{n}.jpg").read_bytes() == image
    assert "stamped" not in capsys.readouterr().out


def test_dry_run_writes_stamped_pages(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text(STAMP_ON)
    image = real_jpeg()
    renderer = FakeRenderer(3, image=image)
    assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, renderer, None, CLOCK) == 0
    out = workdir / "out"
    assert (out / "page-1.jpg").read_bytes() != image
    assert (out / "page-2.jpg").read_bytes() == image
    assert (out / "page-3.jpg").read_bytes() == image
    with Image.open(out / "page-1.jpg") as page:
        assert page.size == (400, 600)
        # Top-right: the stamp (dark text); bottom-left: still the white page.
        gray = page.convert("L")
        assert darkest(gray.crop((200, 0, 400, 100))) < 100
        assert darkest(gray.crop((0, 300, 200, 600))) > 240
    assert "Dry run: stamped 1 page(s)" in capsys.readouterr().out


def test_stamp_text_gets_caption_and_page(workdir: Path) -> None:
    (workdir / "config.toml").write_text(
        STAMP_ON + 'pages = "all"\ntext = "{{ caption }} {{ page }}/{{ pages }} {{ file_name }}"\n'
    )
    seen: list[str] = []
    real = pipeline.stamp_pages

    def spy(pages, text_for, which, style, quality):
        seen.extend(text_for(n) for n in range(1, len(pages) + 1))
        return real(pages, text_for, which, style, quality)

    renderer = FakeRenderer(2, image=real_jpeg())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pipeline, "stamp_pages", spy)
        assert main(["once", "--dry-run", "--pdf", "in.pdf"], {}, renderer, None, CLOCK) == 0
    assert seen == ["KW 51/2026 1/2 in", "KW 51/2026 2/2 in"]


def test_send_stamps_before_sending(workdir: Path) -> None:
    (workdir / "config.toml").write_text(STAMP_ON)
    image = real_jpeg()
    telegram = FakeTelegramClient()
    renderer = FakeRenderer(1, image=image)
    assert main(["once", "--pdf", "in.pdf"], TELEGRAM_ENV, renderer, None, CLOCK, telegram) == 0
    sent = telegram.calls[0]
    assert sent.method == "sendPhoto"
    assert sent.files[0].read_bytes() != image


def test_stamp_unreadable_page_fails_run(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text(STAMP_ON)
    telegram = FakeTelegramClient()
    renderer = FakeRenderer(1, image=b"not a jpeg")
    code = main(["once", "--pdf", "in.pdf"], TELEGRAM_ENV, renderer, None, CLOCK, telegram)
    assert code == 1
    assert "stamp failed: stamp: cannot read page image" in capsys.readouterr().err
    (call,) = telegram.calls
    assert call.method == "sendMessage"
    assert call.text is not None
    assert call.text.startswith("⚠️ kita-service: stamp failed — stamp: cannot read page image")


def test_check_config_stamp_off(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert "Stamp: off\n" in out
    assert "Stamp text" not in out


def test_check_config_stamp_on(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text(STAMP_ON + 'text = "{{ caption }} – {{ page }}"\n')
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert (
        "Stamp: on, first page, top-right, font size 0.025 and margin 0.015 of the page height, "
        "bundled font, colour #000000ff on #ffffffcc\n"
    ) in out
    assert "Stamp text (example values, page 1):\n  KW 51/2026 Sommerfest – 1\n" in out


@pytest.mark.parametrize(
    ("stamp", "match"),
    [
        ('position = "middle"', "stamp.position: must be one of"),
        ('color = "red"', "stamp.color: must be a colour"),
        ('text = "{{ seite }}"', "stamp.text: unknown template variable(s) seite"),
        ('text = "{{ date "', "stamp.text: template syntax error on line 1"),
    ],
)
def test_bad_stamp_exit_2(
    workdir: Path, stamp: str, match: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (workdir / "config.toml").write_text(f"{STAMP_ON}{stamp}\n")
    for args in (["check-config"], ["once", "--dry-run", "--pdf", "in.pdf"]):
        assert main(args, {}, FakeRenderer(1), None, CLOCK) == 2
        assert match in capsys.readouterr().err


def test_check_config_pdf_too_large_fail(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workdir / "config.toml").write_text('[telegram]\npdf_too_large = "fail"\n')
    assert main(["check-config"], {}, None, None, CLOCK) == 0
    out = capsys.readouterr().out
    assert "Telegram: page images, then the PDF (nothing sent if it is over 50.0 MB); " in out
