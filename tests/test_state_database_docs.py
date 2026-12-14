"""docs/reference/state-database.md describes the schema `kita_service.store` actually creates."""

import re
from pathlib import Path

import pytest

from kita_service.errors import FailedStep
from kita_service.post import Kind
from kita_service.store import SCHEMA_VERSION, NoteOutcome, PostSource, SeenOutcome, Store

PAGE = (Path(__file__).parent.parent / "docs" / "reference" / "state-database.md").read_text(
    encoding="utf-8"
)


def _schema() -> dict[str, list[str]]:
    """Table -> column names, of a freshly migrated database, in creation order."""
    with Store(":memory:") as store:
        conn = store._conn
        tables = [
            name
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid"
            )
        ]
        return {t: [row[1] for row in conn.execute(f"PRAGMA table_info({t})")] for t in tables}


SCHEMA = _schema()


def _sections() -> dict[str, str]:
    """Table heading (``### `name` ``) -> the text up to the next heading."""
    parts = re.split(r"^### `(\w+)`$", PAGE, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_every_table_has_a_section() -> None:
    assert list(_sections()) == list(SCHEMA)


@pytest.mark.parametrize("table", sorted(SCHEMA))
def test_columns_match(table: str) -> None:
    documented = re.findall(r"^\| `(\w+)` \| `\w+` \|", _sections()[table], flags=re.MULTILINE)
    assert documented == SCHEMA[table]


def test_schema_version() -> None:
    assert f"the current one is **{SCHEMA_VERSION}**" in PAGE
    versions = re.findall(r"^\| (\d+) \|", PAGE, flags=re.MULTILINE)
    assert versions == [str(v) for v in range(1, SCHEMA_VERSION + 1)]


@pytest.mark.parametrize(
    "value",
    [
        *PostSource,
        *SeenOutcome,
        *NoteOutcome,
        *FailedStep,
        Kind.PHOTO,
        f"{Kind.ALBUM}:1",
        Kind.DOCUMENT,
    ],
)
def test_stored_value_is_listed(value: str) -> None:
    assert f"`{value}`" in PAGE
