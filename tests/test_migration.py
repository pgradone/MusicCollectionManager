"""
tools/migrate_to_postgres.py: copying a SQLite database into PostgreSQL.

Skipped when pgserver / psycopg are not installed.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import optional_import, pg_run

psycopg = optional_import("psycopg", module_level=True)

from tools.migrate_to_postgres import (  # noqa: E402
    COERCED,
    FAILED,
    OK,
    MigrationError,
    convert,
    main,
    migrate,
    pg_type_for,
)

TEST_DATABASE = Path(__file__).resolve().parent / "Musi_crud_test.db"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pg_rows(dsn: str, sql: str, params: Any = None) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn) as connection:
        return pg_run(connection, sql, params).fetchall()


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    target = tmp_path / "source.db"
    shutil.copy2(TEST_DATABASE, target)
    return target


def sqlite_rows(path: Path, table: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as connection:
        return connection.execute(f'SELECT * FROM "{table}"').fetchall()


def normal(value: Any) -> Any:
    """One shape for what SQLite and PostgreSQL each hand back."""

    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
        return value + " 00:00:00"  # a date alone is midnight
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return value


# ============================================================
# A real database, copied whole
# ============================================================


def test_every_table_and_row_is_copied(source: Path, pg_dsn: str) -> None:
    report = migrate(source, pg_dsn)

    assert report.ok, report.render()
    with closing(sqlite3.connect(source)) as connection:
        tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    assert sorted(t.name for t in report.tables) == sorted(tables)
    for table in report.tables:
        assert table.source_rows == table.copied_rows == len(sqlite_rows(source, table.name))
        assert pg_rows(pg_dsn, f'SELECT COUNT(*) FROM "{table.name}"')[0][0] == table.copied_rows


def test_every_value_is_the_same_after_the_copy(source: Path, pg_dsn: str) -> None:
    migrate(source, pg_dsn)

    with closing(sqlite3.connect(source)) as connection:
        tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]

    for table in tables:
        wanted = sorted((tuple(normal(v) for v in row) for row in sqlite_rows(source, table)), key=repr)
        got = sorted((tuple(normal(v) for v in row) for row in pg_rows(pg_dsn, f'SELECT * FROM "{table}"')), key=repr)
        assert got == wanted, table


def test_the_source_file_is_never_changed(source: Path, pg_dsn: str) -> None:
    before = digest(source)

    migrate(source, pg_dsn)

    assert digest(source) == before


def test_keys_foreign_keys_and_indexes_are_created(source: Path, pg_dsn: str) -> None:
    migrate(source, pg_dsn)

    with closing(sqlite3.connect(source)) as connection:
        declared = sum(
            len({r[0] for r in connection.execute(f"PRAGMA foreign_key_list('{t[0]}')")})
            for t in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        )
    constraints = pg_rows(pg_dsn, "SELECT contype, convalidated FROM pg_constraint WHERE connamespace = 'public'::regnamespace")
    foreign = [c for c in constraints if c[0] == "f"]

    assert len(foreign) == declared > 0
    assert all(c[1] for c in foreign)  # validated: no orphans
    assert sum(1 for c in constraints if c[0] == "p") == 11  # a primary key per table


def test_new_rows_continue_from_the_highest_key(source: Path, pg_dsn: str) -> None:
    migrate(source, pg_dsn)
    highest = max(r[0] for r in sqlite_rows(source, "Artists"))

    with psycopg.connect(pg_dsn) as connection:
        new = pg_run(connection, 'INSERT INTO "Artists" ("Surname") VALUES (%s) RETURNING "ArtistID"', ("ZzzNext",)).fetchone()

    assert new is not None and new[0] == highest + 1


def test_existing_tables_are_not_overwritten_unless_asked(source: Path, pg_dsn: str) -> None:
    migrate(source, pg_dsn)

    with pytest.raises(MigrationError, match="already has.*--drop"):
        migrate(source, pg_dsn)

    again = migrate(source, pg_dsn, drop_existing=True)  # replaces, never doubles
    assert again.ok
    assert pg_rows(pg_dsn, 'SELECT COUNT(*) FROM "Artists"')[0][0] == len(sqlite_rows(source, "Artists"))


def test_a_missing_source_is_refused(tmp_path: Path, pg_dsn: str) -> None:
    with pytest.raises(MigrationError, match="not found"):
        migrate(tmp_path / "nothing.db", pg_dsn)


# ============================================================
# Untidy data: SQLite is loosely typed, PostgreSQL is not
# ============================================================


@pytest.fixture()
def untidy(tmp_path: Path) -> Path:
    path = tmp_path / "untidy.db"
    with closing(sqlite3.connect(path)) as c:
        c.executescript(
            """
            CREATE TABLE Parent (ParentID INTEGER PRIMARY KEY, Name TEXT);
            CREATE TABLE Child (
                ChildID INTEGER PRIMARY KEY,
                ParentID INTEGER REFERENCES Parent(ParentID),
                Count INTEGER, Price REAL, Label TEXT NOT NULL, Made DATETIME,
                Qty INTEGER NOT NULL
            );
            CREATE TABLE Link (A TEXT, B TEXT, Note TEXT, PRIMARY KEY (A, B));
            INSERT INTO Parent VALUES (1, 'one'), (2, 'two');
            INSERT INTO Child VALUES (1, 1, 5, 2.5, 'fine', '2001-02-03 04:05:06', 1);
            INSERT INTO Child VALUES (2, 1, '12', '7.25', 'text numbers', '2001-02-03', 1);
            INSERT INTO Child VALUES (3, 2, 'abc', 'xyz', 'cannot convert', 'not a date', 1);
            INSERT INTO Child VALUES (4, 2, '', '', 'empty strings', '', 1);
            INSERT INTO Child VALUES (5, 99, 1, 1.0, 'orphan: parent 99 is missing', NULL, 1);
            INSERT INTO Child VALUES (6, NULL, NULL, NULL, 'a required number holds text', NULL, 'many');
            INSERT INTO Link VALUES ('a', 'b', 'ok'), ('c', NULL, 'half a key');
            """
        )
        c.commit()
    return path


def test_untidy_values_are_converted_where_clear_and_reported_where_not(untidy: Path, pg_dsn: str) -> None:
    report = migrate(untidy, pg_dsn)
    child = next(t for t in report.tables if t.name == "Child")

    assert not report.ok
    assert child.source_rows == 6
    assert child.copied_rows == 5  # row 6: its required Qty is 'many'
    assert any("ChildID=6" in s and "Qty" in s for s in child.skipped)
    # 'abc' (Count), 'xyz' (Price), 'not a date' (Made) and 'many' (Qty)
    assert child.nulled == 4
    assert any("'abc'" in p for p in child.problems)

    rows = {r[0]: r for r in pg_rows(pg_dsn, 'SELECT "ChildID","Count","Price","Made" FROM "Child"')}
    assert rows[2][1:3] == (12, 7.25)  # '12' and '7.25' read as numbers
    assert rows[2][3] == datetime(2001, 2, 3)  # a date alone is midnight
    assert rows[3][1:] == (None, None, None)
    assert rows[4][1:] == (None, None, None)  # empty strings are NULL


def test_a_row_with_half_a_key_is_skipped_and_listed(untidy: Path, pg_dsn: str) -> None:
    report = migrate(untidy, pg_dsn)
    link = next(t for t in report.tables if t.name == "Link")

    assert (link.source_rows, link.copied_rows) == (2, 1)
    assert any("A='c'" in s for s in link.skipped)


def test_rows_pointing_at_a_missing_parent_are_reported_not_hidden(untidy: Path, pg_dsn: str) -> None:
    report = migrate(untidy, pg_dsn)

    problem = next(p for p in report.constraint_problems if "Child" in p)
    assert "1 row(s) point at a missing Parent row" in problem
    assert "new data only" in problem
    # The constraint exists for new rows even though old ones are not checked.
    state = pg_rows(pg_dsn, "SELECT convalidated FROM pg_constraint WHERE contype = 'f'")
    assert state == [(False,)]


def test_the_printed_report_names_what_happened(untidy: Path, pg_dsn: str) -> None:
    text = migrate(untidy, pg_dsn).render()

    assert "Child" in text and "row(s) skipped" in text
    assert "set to NULL" in text
    assert "missing Parent row" in text
    assert "finished - see the notes above" in text


def test_a_clean_report_says_so(source: Path, pg_dsn: str) -> None:
    text = migrate(source, pg_dsn).render()

    assert "RESULT: complete" in text and "finished" not in text


# ============================================================
# Conversion rules and type mapping
# ============================================================


@pytest.mark.parametrize(
    ("value", "pg_type", "expected", "status"),
    [
        (None, "bigint", None, OK),
        (7, "bigint", 7, OK),
        (7.0, "bigint", 7, COERCED),
        (7.5, "bigint", None, FAILED),
        ("42", "bigint", 42, COERCED),
        (" 42 ", "bigint", 42, COERCED),
        ("4.0", "bigint", 4, COERCED),
        ("", "bigint", None, COERCED),
        ("x", "bigint", None, FAILED),
        (3, "double precision", 3.0, OK),  # widening loses nothing
        ("2.5", "double precision", 2.5, COERCED),
        ("", "double precision", None, COERCED),
        ("x", "double precision", None, FAILED),
        ("a", "text", "a", OK),
        (12, "text", "12", COERCED),
        (b"hi", "text", "hi", COERCED),
        ("1997-07-11 23:00:00", "timestamp", datetime(1997, 7, 11, 23), OK),
        ("1997-07-11", "timestamp", datetime(1997, 7, 11), COERCED),
        ("11/07/1997", "timestamp", datetime(1997, 7, 11), COERCED),
        ("", "timestamp", None, COERCED),
        ("later", "timestamp", None, FAILED),
        (123, "timestamp", None, FAILED),
    ],
)
def test_conversion(value: Any, pg_type: str, expected: Any, status: str) -> None:
    assert convert(value, pg_type) == (expected, status)


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("INTEGER", "bigint"), ("INT", "bigint"), ("BIGINT", "bigint"),
        ("TEXT", "text"), ("VARCHAR(20)", "text"), ("", "text"),
        ("REAL", "double precision"), ("NUMERIC", "double precision"),
        ("DECIMAL(10,2)", "double precision"), ("FLOAT", "double precision"),
        ("DATETIME", "timestamp"), ("TIMESTAMP", "timestamp"), ("DATE", "date"),
        ("BLOB", "bytea"),
    ],
)
def test_type_mapping(declared: str, expected: str) -> None:
    assert pg_type_for(declared) == expected


# ============================================================
# The command line
# ============================================================


def test_the_command_line_migrates_and_exits_zero(source: Path, pg_dsn: str, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--sqlite", str(source), "--dsn", pg_dsn])

    assert code == 0
    assert "Artists" in capsys.readouterr().out


def test_the_command_line_exits_one_when_the_data_needed_adjusting(untidy: Path, pg_dsn: str) -> None:
    assert main(["--sqlite", str(untidy), "--dsn", pg_dsn]) == 1


def test_the_command_line_explains_a_refusal_and_exits_two(source: Path, pg_dsn: str, capsys: pytest.CaptureFixture[str]) -> None:
    main(["--sqlite", str(source), "--dsn", pg_dsn])

    assert main(["--sqlite", str(source), "--dsn", pg_dsn]) == 2
    assert "--drop" in capsys.readouterr().err


def test_the_command_line_needs_a_connection_string(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCM_POSTGRES_DSN", raising=False)

    with pytest.raises(SystemExit):
        main(["--sqlite", str(source)])
