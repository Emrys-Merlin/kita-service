from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from kita_service.config import ConfigError, parse_config
from kita_service.message import render_message
from kita_service.templates import (
    CAPTION_LIMIT,
    CHECK_ASKED_VARIABLES,
    ERROR_ONLY,
    ERROR_VARIABLES,
    INGEST_NAME_VARIABLES,
    INGEST_ONLY,
    MESSAGE_VARIABLES,
    NOTE_QUESTION_VARIABLES,
    NOTE_REMINDER_VARIABLES,
    NOTICE_VARIABLES,
    PDF_TOO_LARGE_VARIABLES,
    STAMP_ONLY,
    STAMP_VARIABLES,
    TIME_VARIABLES,
    VARIABLES,
    VERSION_VARIABLES,
    TemplateRenderError,
    caption_length,
    check_caption,
    compile_template,
    example_values,
    german_duration,
    template_values,
    time_values,
)

BERLIN = ZoneInfo("Europe/Berlin")


def values(now: datetime, **kw: object) -> dict[str, object]:
    args: dict = {"file_name": "plan", "pages": 3, "note": ""} | kw
    return template_values(now, BERLIN, **args)


def render(source: str, now: datetime | None = None, **kw: object) -> str:
    template = compile_template(source, MESSAGE_VARIABLES, "message.template")
    return template.render(values(now or datetime(2026, 12, 14, 17, tzinfo=UTC), **kw))


def test_values_table_matches() -> None:
    assert set(values(datetime(2026, 1, 1, tzinfo=UTC))) == MESSAGE_VARIABLES
    assert set(VARIABLES) == (
        STAMP_VARIABLES
        | ERROR_VARIABLES
        | INGEST_NAME_VARIABLES
        | NOTE_REMINDER_VARIABLES
        | CHECK_ASKED_VARIABLES
        | PDF_TOO_LARGE_VARIABLES
        | VERSION_VARIABLES
    )
    assert TIME_VARIABLES | {"file_name", "size", "limit"} == PDF_TOO_LARGE_VARIABLES
    assert TIME_VARIABLES | {"file_name", "pages"} == NOTE_QUESTION_VARIABLES
    assert NOTE_QUESTION_VARIABLES | {"remaining"} == NOTE_REMINDER_VARIABLES
    assert TIME_VARIABLES | {"count"} == CHECK_ASKED_VARIABLES
    assert TIME_VARIABLES | {"version"} == VERSION_VARIABLES
    assert INGEST_NAME_VARIABLES == TIME_VARIABLES | INGEST_ONLY
    assert not INGEST_ONLY & STAMP_VARIABLES
    assert STAMP_VARIABLES == MESSAGE_VARIABLES | STAMP_ONLY
    assert not MESSAGE_VARIABLES & STAMP_ONLY
    assert ERROR_VARIABLES == TIME_VARIABLES | ERROR_ONLY
    assert NOTICE_VARIABLES == TIME_VARIABLES
    assert set(time_values(datetime(2026, 1, 1, tzinfo=UTC), BERLIN)) == TIME_VARIABLES
    assert set(example_values(BERLIN)) == set(VARIABLES) - STAMP_ONLY


def test_berlin_date_just_after_midnight_utc_offset() -> None:
    # 23:30 UTC on Sunday 13 Dec is already Monday 14 Dec in Berlin (ISO week 51).
    now = datetime(2026, 12, 13, 23, 30, tzinfo=UTC)
    v = values(now)
    assert v["date"] == "14.12.2026"
    assert (v["year"], v["month"], v["day"]) == (2026, "12", "14")
    assert v["iso_week"] == "51"
    local = v["now"]
    assert isinstance(local, datetime)
    assert local == now
    assert local.tzinfo == BERLIN
    assert values(datetime(2026, 12, 13, 22, 59, tzinfo=UTC))["date"] == "13.12.2026"


def test_iso_week_at_year_boundary() -> None:
    # Fri 1 Jan 2027 belongs to ISO week 53 of 2026; Mon 4 Jan 2027 is week 01 of 2027.
    v = values(datetime(2027, 1, 1, 12, tzinfo=BERLIN))
    assert (v["iso_week"], v["iso_year"], v["year"]) == ("53", 2026, 2027)
    v = values(datetime(2027, 1, 4, 12, tzinfo=BERLIN))
    assert (v["iso_week"], v["iso_year"]) == ("01", 2027)
    # Mon 29 Dec 2025 is already week 01 of 2026.
    v = values(datetime(2025, 12, 29, 12, tzinfo=BERLIN))
    assert (v["iso_week"], v["iso_year"], v["year"]) == ("01", 2026, 2025)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValueError, match="naive"):
        template_values(datetime(2026, 1, 1), BERLIN, file_name="x", pages=1)  # noqa: DTZ001


def test_default_template() -> None:
    template = parse_config({}).message.template
    now = datetime(2026, 12, 7, 9, tzinfo=BERLIN)
    assert template.render(values(now)) == "KW 50/2026"
    assert template.render(values(now, note="Sommerfest")) == "KW 50/2026 Sommerfest"


def test_conditional_and_filter() -> None:
    source = "{{ file_name | upper }}{% if pages > 10 %} (lang){% endif %}"
    assert render(source, pages=11) == "PLAN (lang)"
    assert render(source, pages=10) == "PLAN"
    assert render("{{ now.strftime('%A') }}, {{ '%02d' % pages }}") == "Monday, 03"


def test_whitespace_stripped_and_multiline() -> None:
    source = "\n  Hallo\n{% if note %}\n{{ note }}\n{% endif %}\nKW {{ iso_week }}\n\n"
    assert render(source, note="Fest") == "Hallo\nFest\nKW 51"
    assert render(source) == "Hallo\nKW 51"


def test_sandbox_blocks_internals() -> None:
    with pytest.raises(TemplateRenderError, match=r"message.template: .*SecurityError"):
        render("{{ now.__class__ }}")


def test_runtime_failure_names_the_key() -> None:
    with pytest.raises(TemplateRenderError, match=r"message.template: rendering failed"):
        render("{{ 1 / (pages - pages) }}")


@pytest.mark.parametrize(
    ("source", "match"),
    [
        ("{{ date ", r"message.template: template syntax error on line 1"),
        ("ok\n{% if %}", r"message.template: template syntax error on line 2"),
        ("{{ datum }}", r"message.template: unknown template variable\(s\) datum; allowed: "),
        ("{{ page }}", r"unknown template variable\(s\) page"),
        (42, r"message.template: must be a string"),
    ],
)
def test_compile_errors(source: object, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        compile_template(source, MESSAGE_VARIABLES, "message.template")


def test_own_allowed_set_per_template() -> None:
    stamp = compile_template("S. {{ page }}/{{ pages }}", MESSAGE_VARIABLES | {"page"}, "stamp")
    assert stamp.render({"page": 2, "pages": 5, "unused": 1}) == "S. 2/5"


def test_caption_length_counts_utf16() -> None:
    assert caption_length("äöü") == 3
    assert caption_length("🎉") == 2
    assert check_caption("x" * CAPTION_LIMIT, "m") == "x" * CAPTION_LIMIT
    with pytest.raises(TemplateRenderError, match="m: the text is 1025 characters long"):
        check_caption("x" * (CAPTION_LIMIT + 1), "m")


def test_example_values() -> None:
    v = example_values(BERLIN)
    assert v["note"] == "Sommerfest"
    assert v["date"] == "14.12.2026"
    assert example_values(BERLIN, datetime(2027, 1, 1, tzinfo=BERLIN))["date"] == "01.01.2027"


def test_render_message() -> None:
    config = parse_config({"message": {"template": "{{ file_name }}: {{ pages }} S. {{ note }}"}})
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    assert render_message(config, now, file_name="Plan", pages=2) == "Plan: 2 S."
    assert render_message(config, now, file_name="P", pages=1, note="X") == "P: 1 S. X"


def test_render_message_too_long_at_run_time() -> None:
    config = parse_config({"message": {"template": "{{ file_name }}"}})
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    with pytest.raises(TemplateRenderError, match=r"message\.template: the text is 2000"):
        render_message(config, now, file_name="x" * 2000, pages=1)


@pytest.mark.parametrize(
    ("duration", "text"),
    [
        (timedelta(hours=6), "6 Stunden"),
        (timedelta(hours=6) - timedelta(seconds=59), "6 Stunden"),
        (timedelta(hours=5, minutes=50), "5 Stunden 45 Minuten"),
        (timedelta(hours=1), "1 Stunde"),
        (timedelta(hours=1, minutes=30), "1 Stunde 30 Minuten"),
        (timedelta(minutes=45), "45 Minuten"),
        (timedelta(minutes=1), "1 Minute"),
        (timedelta(seconds=5), "1 Minute"),
        (timedelta(0), "1 Minute"),
    ],
)
def test_german_duration(duration: timedelta, text: str) -> None:
    assert german_duration(duration) == text
