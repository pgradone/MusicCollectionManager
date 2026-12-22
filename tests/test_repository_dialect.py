"""
=========================================================
Music Collection Manager
Repository Dialect Tests
=========================================================

Milestone 8B (1/N)

core/dialect.py holds the few SQL facts that differ between
databases: placeholder style, identifier quoting, and paging. These
tests

* pin down the SQLite dialect text,
* prove Repository takes all of those from the dialect by running it
  through a deliberately different one (numbered ?1 ?2 placeholders
  and [bracketed] names, both of which SQLite also accepts) and
  checking that every statement is numbered correctly and every
  operation gives the same answers, and
* check the lookup by key sends no paging syntax.

They run against the dedicated CRUD test database.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core.context import DatabaseContext
from core.dialect import POSTGRES, SQLITE, SqlDialect, SqliteDialect
from core.repository import Repository, RepositoryValidationError, repository_for

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE = PROJECT_ROOT / "tests" / "Musi_crud_test.db"


class NumberedBracketDialect(SqliteDialect):
    """Not a real database: SQLite's own alternative spellings."""

    name = "numbered placeholders, bracketed names"

    def placeholder(self, position: int) -> str:
        return f"?{position}"

    def quote_identifier(self, identifier: str) -> str:
        return f"[{identifier}]"


ALTERNATIVE = NumberedBracketDialect()


@pytest.fixture()
def context() -> Iterator[DatabaseContext]:
    db_context = DatabaseContext()
    original_path = db_context.database.database

    db_context.database.database = TEST_DATABASE
    db_context.start(load_schema=True)

    try:
        yield db_context
    finally:
        db_context.close()
        db_context.database.database = original_path


# ============================================================
# The SQLite dialect
# ============================================================


@pytest.mark.sqlite_only
def test_sqlite_is_the_default_dialect(context: DatabaseContext) -> None:
    assert isinstance(context.database.dialect, SqliteDialect)
    assert repository_for(context, "Artists").dialect is context.database.dialect


def test_sqlite_dialect_spells_placeholders_and_names() -> None:
    assert SQLITE.placeholder(1) == "?"
    assert SQLITE.placeholder(7) == "?"
    assert SQLITE.quote_identifier("Artists") == '"Artists"'
    assert SQLITE.quote_identifier("Catalog#") == '"Catalog#"'
    assert SQLITE.quote_identifier('odd"name') == '"odd""name"'


@pytest.mark.parametrize(
    ("limit", "offset", "expected_sql", "expected_parameters"),
    [
        (None, None, "", []),
        (5, None, " LIMIT ?", [5]),
        (5, 10, " LIMIT ? OFFSET ?", [5, 10]),
        (0, 0, " LIMIT ? OFFSET ?", [0, 0]),
        # SQLite will not take an OFFSET on its own, so an unbounded
        # LIMIT is added.
        (None, 10, " LIMIT -1 OFFSET ?", [10]),
    ],
)
def test_sqlite_paging(
    limit: int | None,
    offset: int | None,
    expected_sql: str,
    expected_parameters: list[Any],
) -> None:
    assert SQLITE.paging(limit, offset, 1) == (expected_sql, expected_parameters)
    # '?' is not numbered, so where the values start does not matter.
    assert SQLITE.paging(limit, offset, 9) == (expected_sql, expected_parameters)


@pytest.mark.parametrize(
    ("limit", "offset", "expected_sql"),
    [
        (5, 10, " LIMIT ?3 OFFSET ?4"),
        (5, None, " LIMIT ?3"),
        (None, 10, " LIMIT -1 OFFSET ?3"),
    ],
)
def test_a_numbered_dialect_continues_numbering_after_earlier_values(
    limit: int | None, offset: int | None, expected_sql: str
) -> None:
    sql, _ = ALTERNATIVE.paging(limit, offset, 3)

    assert sql == expected_sql


@pytest.mark.parametrize(
    ("limit", "offset", "message"),
    [(-1, None, "limit"), (None, -1, "offset"), (3, -2, "offset")],
)
def test_negative_paging_values_are_rejected(
    context: DatabaseContext,
    limit: int | None,
    offset: int | None,
    message: str,
) -> None:
    artists = repository_for(context, "Artists")

    with pytest.raises(RepositoryValidationError, match=message):
        artists.all(limit=limit, offset=offset)


def test_an_empty_identifier_is_rejected(context: DatabaseContext) -> None:
    with pytest.raises(RepositoryValidationError, match="Identifier"):
        repository_for(context, "Artists")._quote_identifier("")


# ============================================================
# Repository through a different dialect
# ============================================================


def to_sqlite(sql: str) -> str:
    """
    Rewrite the alternative dialect's SQL into plain SQLite spelling so
    it can be run. Python's sqlite3 deprecates numbered placeholders
    when the values are a plain list, so the alternative text is what
    gets recorded and checked, and only this translated copy executes.
    Dropping the numbers is valid only if they run 1..n in order, which
    assert_numbered_correctly() checks separately.
    """

    sql = re.sub(r"\?\d+", "?", sql)

    return re.sub(r"\[([^\]]+)\]", r'"\1"', sql)


class SqlRecorder:
    """Records every statement the repository sends, with its values."""

    def __init__(self, database: Any, translate: Any = None) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self._database = database
        self._translate = translate or (lambda sql: sql)
        # fetchone() and fetchall() both run their SQL through
        # execute(), so wrapping execute() alone sees every statement
        # exactly once.
        self._originals = {"execute": database.execute}

        for name, original in self._originals.items():
            setattr(database, name, self._wrap(original))

    def _wrap(self, original: Any) -> Any:
        def recorded(
            sql: str, parameters: Any = None, *args: Any, **kwargs: Any
        ) -> Any:
            self.statements.append((sql, tuple(parameters or ())))
            return original(self._translate(sql), parameters, *args, **kwargs)

        return recorded

    def restore(self) -> None:
        for name, original in self._originals.items():
            setattr(self._database, name, original)


def assert_numbered_correctly(statements: list[tuple[str, tuple[Any, ...]]]) -> None:
    """Every statement uses only ?N placeholders, 1..n, once each, in order."""

    for sql, values in statements:
        if not values:
            continue

        numbers = [int(n) for n in re.findall(r"\?(\d+)", sql)]
        assert "?" not in re.sub(r"\?\d+", "", sql), f"bare '?' in: {sql}"
        assert numbers == list(range(1, len(values) + 1)), (
            f"placeholders {numbers} do not match {len(values)} values in: {sql}"
        )


def exercise(repository: Repository, label: str) -> dict[str, Any]:
    """The same sequence of operations, returning what they produced."""

    results: dict[str, Any] = {}
    key = repository.insert({"Surname": label, "Name": "Dialect"}, commit=True)

    try:
        results["get"] = repository.require(key)["Surname"]
        results["find"] = [
            r["ArtistID"]
            for r in repository.find(
                {"Surname": label, "Name": "Dialect"}, limit=5, offset=0
            )
        ] == [key]
        results["count"] = repository.count({"Surname": label, "Name": "Dialect"})
        results["update"] = repository.update(key, {"Name": "Changed"}, commit=True)
        results["after"] = repository.require(key)["Name"]
        results["page"] = [r["ArtistID"] for r in repository.all(limit=3, offset=2)]
        results["offset_only"] = len(repository.all(offset=len(repository.all()) - 2))
    finally:
        results["delete"] = repository.delete(key, commit=True)

    results["gone"] = repository.get(key) is None

    return results


@pytest.mark.sqlite_only
def test_every_statement_is_numbered_and_quoted_by_the_dialect(
    context: DatabaseContext,
) -> None:
    repository = Repository(context, "Artists", dialect=ALTERNATIVE)
    recorder = SqlRecorder(context.database, translate=to_sqlite)

    try:
        exercise(repository, "ZzzDialectNumbered")
    finally:
        recorder.restore()

    statements = recorder.statements
    assert any(sql.startswith("INSERT") for sql, _ in statements)
    assert any(sql.startswith("UPDATE") for sql, _ in statements)
    assert any(sql.startswith("DELETE") for sql, _ in statements)
    assert_numbered_correctly(statements)

    # The names came from the dialect, too: never SQLite's double quotes.
    assert all('"' not in sql for sql, _ in statements)
    assert any("[Artists]" in sql for sql, _ in statements)


@pytest.mark.sqlite_only
def test_update_numbers_the_key_after_the_assigned_values(
    context: DatabaseContext,
) -> None:
    repository = Repository(context, "Artists", dialect=ALTERNATIVE)
    recorder = SqlRecorder(context.database, translate=to_sqlite)

    try:
        key = repository.insert({"Surname": "ZzzDialectUpdate"}, commit=True)
        try:
            repository.update(
                key, {"Name": "A", "Surname": "ZzzDialectUpdated"}, commit=True
            )
        finally:
            repository.delete(key, commit=True)
    finally:
        recorder.restore()

    update_sql, update_values = next(
        item for item in recorder.statements if item[0].startswith("UPDATE")
    )
    assert len(update_values) == 3  # two assigned values, then the key
    assert update_values[-1] == key
    assert re.search(r"WHERE \[ArtistID\] = \?3", update_sql)


@pytest.mark.sqlite_only
def test_a_different_dialect_gives_the_same_answers(
    context: DatabaseContext,
) -> None:
    default = exercise(repository_for(context, "Artists"), "ZzzDialectSame")

    recorder = SqlRecorder(context.database, translate=to_sqlite)
    try:
        other = exercise(
            Repository(context, "Artists", dialect=ALTERNATIVE), "ZzzDialectSame"
        )
    finally:
        recorder.restore()

    assert default == other
    assert default["find"] is True and default["count"] == 1
    assert_numbered_correctly(recorder.statements)


def test_looking_up_one_row_by_key_sends_no_paging_syntax(
    context: DatabaseContext,
) -> None:
    artists = repository_for(context, "Artists")
    recorder = SqlRecorder(context.database)

    try:
        assert artists.get(1) is not None
    finally:
        recorder.restore()

    assert recorder.statements
    assert all("LIMIT" not in sql.upper() for sql, _ in recorder.statements)


def test_a_dialect_must_implement_every_method() -> None:
    class Incomplete(SqlDialect):
        name = "incomplete"

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


# ============================================================
# Ordering: a total order that is the same on every database
# ============================================================


@pytest.mark.parametrize(
    ("dialect", "data_type", "expected"),
    [
        (SQLITE, "TEXT", '"T"'),
        (POSTGRES, "TEXT", '"T" COLLATE "C"'),
        (POSTGRES, "text", '"T" COLLATE "C"'),
        (POSTGRES, "INTEGER", '"T"'),
        (POSTGRES, "REAL", '"T"'),
        (POSTGRES, "DATETIME", '"T"'),
    ],
)
def test_order_expression(dialect: SqlDialect, data_type: str, expected: str) -> None:
    assert dialect.order_expression('"T"', data_type) == expected


def _order(context: DatabaseContext, table: str, order_by: Any, descending: bool = False,
           dialect: SqlDialect = SQLITE) -> str:
    return Repository(context, table, dialect=dialect)._order_sql(order_by, descending)


def test_no_ordering_asked_for_means_none_is_added(context: DatabaseContext) -> None:
    assert _order(context, "Songs", None) == ""


def test_ties_are_broken_by_the_primary_key(context: DatabaseContext) -> None:
    assert _order(context, "Songs", "Title") == ' ORDER BY "Title" ASC, "SongID" ASC'
    assert _order(context, "Artists", ["Surname", "Name"]) == (
        ' ORDER BY "Surname", "Name" ASC, "ArtistID" ASC'
    )


def test_ordering_by_the_key_itself_adds_nothing(context: DatabaseContext) -> None:
    assert _order(context, "Songs", "SongID") == ' ORDER BY "SongID" ASC'


def test_the_tie_break_stays_ascending_when_the_order_is_descending(
    context: DatabaseContext,
) -> None:
    assert _order(context, "Songs", "Title", descending=True) == (
        ' ORDER BY "Title" DESC, "SongID" ASC'
    )


def test_a_table_without_a_single_key_gets_no_tie_break(context: DatabaseContext) -> None:
    assert _order(context, "Sing", "ArtistID") == ' ORDER BY "ArtistID" ASC'


def test_postgres_sorts_text_by_bytes_but_not_numbers(context: DatabaseContext) -> None:
    text = _order(context, "Songs", ["Title", "BPM"], dialect=POSTGRES)

    assert text == ' ORDER BY "Title" COLLATE "C", "BPM" ASC, "SongID" ASC'


def test_equal_titles_come_back_in_key_order(context: DatabaseContext) -> None:
    songs = repository_for(context, "Songs")
    keys = [songs.insert({"Title": "ZzzOrderTie"}, commit=True) for _ in range(3)]

    try:
        found = songs.find({"Title": "ZzzOrderTie"}, order_by="Title")
        assert [r["SongID"] for r in found] == sorted(keys)

        found = songs.find({"Title": "ZzzOrderTie"}, order_by="Title", descending=True)
        assert [r["SongID"] for r in found] == sorted(keys)  # ties stay in key order
    finally:
        for key in keys:
            songs.delete(key, commit=True)


def test_text_is_ordered_by_bytes_on_every_database(context: DatabaseContext) -> None:
    """Capitals before lower case, as SQLite sorts - not 'apple' before 'Banana'."""

    artists = repository_for(context, "Artists")
    keys = [artists.insert({"Surname": s}, commit=True) for s in ("zzzorder-apple", "ZZZORDER-Banana", "zzzorder-Cherry")]

    try:
        found = artists.find({}, order_by="Surname")
        mine = [
            r["Surname"]
            for r in found
            if (r["Surname"] or "").lower().startswith("zzzorder")
        ]
        assert mine == ["ZZZORDER-Banana", "zzzorder-Cherry", "zzzorder-apple"]
    finally:
        for key in keys:
            artists.delete(key, commit=True)
