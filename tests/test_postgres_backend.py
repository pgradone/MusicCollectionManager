"""
The PostgreSQL backend: what the application relies on a database to do.

Each test starts from a PostgreSQL copy of the CRUD test database (made by
the migration tool) and, where it compares, a SQLite copy of the same file.
Skipped when pgserver / psycopg are not installed.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest import optional_import, pg_run

optional_import("psycopg", module_level=True)


from core.context import DatabaseContext  # noqa: E402
from core.database import DatabaseManager, QueryError  # noqa: E402
from core.postgres import PostgresDatabaseManager  # noqa: E402
from core.repository import Repository, RepositoryValidationError  # noqa: E402
from tools.migrate_to_postgres import migrate  # noqa: E402

TEST_DATABASE = Path(__file__).resolve().parent / "Musi_crud_test.db"


@pytest.fixture()
def copy_of_test_db(tmp_path: Path) -> Path:
    target = tmp_path / "copy.db"
    shutil.copy2(TEST_DATABASE, target)
    return target


@pytest.fixture()
def pg_context(pg_dsn: str, copy_of_test_db: Path) -> Iterator[DatabaseContext]:
    migrate(copy_of_test_db, pg_dsn)
    manager = PostgresDatabaseManager()
    manager.database = pg_dsn
    context = DatabaseContext(database=manager)
    context.start(load_schema=True)
    try:
        yield context
    finally:
        context.close()


@pytest.fixture()
def sqlite_context(copy_of_test_db: Path) -> Iterator[DatabaseContext]:
    manager = DatabaseManager()
    original = manager.database
    manager.database = copy_of_test_db
    context = DatabaseContext(database=manager)
    context.start(load_schema=True)
    try:
        yield context
    finally:
        context.close()
        manager.database = original


# ============================================================
# The schema looks the same to the application
# ============================================================


def _numeric_name(data_type: str) -> str:
    # SQLite's REAL and NUMERIC both become "double precision" in PostgreSQL.
    return "REAL" if data_type.upper() in ("REAL", "NUMERIC") else data_type.upper()


def test_the_schema_is_seen_the_same_way_on_both_databases(
    pg_context: DatabaseContext, sqlite_context: DatabaseContext
) -> None:
    pg, lite = pg_context.schema.tables, sqlite_context.schema.tables

    assert sorted(pg) == sorted(lite)

    for name in sorted(lite):
        p, s = pg[name], lite[name]
        assert [c.name for c in p.columns] == [c.name for c in s.columns], name
        assert [c.primary_key for c in p.columns] == [c.primary_key for c in s.columns], name
        assert [_numeric_name(c.data_type) for c in p.columns] == [
            _numeric_name(c.data_type) for c in s.columns
        ], name
        # a primary key is NOT NULL in PostgreSQL; compare the rest
        assert [c.not_null for c in p.columns if not c.primary_key] == [
            c.not_null for c in s.columns if not c.primary_key
        ], name
        assert sorted(
            (f.column, f.referenced_table, f.referenced_column) for f in p.foreign_keys
        ) == sorted(
            (f.column, f.referenced_table, f.referenced_column) for f in s.foreign_keys
        ), name
        assert p.row_count == s.row_count, name
        assert p.parent_tables == s.parent_tables, name
        assert p.child_tables == s.child_tables, name
        assert p.is_association_table == s.is_association_table, name


def test_columns_are_reported_in_the_applications_vocabulary(
    pg_context: DatabaseContext,
) -> None:
    """The form chooses its widgets by looking for 'date', 'int' or 'real'."""

    def type_of(table: str, column: str) -> str:
        found = pg_context.schema.get_table(table).column(column)
        assert found is not None, f"{table}.{column}"
        return found.data_type

    assert type_of("Songs", "SongID") == "INTEGER"
    assert type_of("Songs", "Title") == "TEXT"
    assert type_of("Songs", "BPM") == "REAL"
    assert "DATE" in type_of("Programs", "DateCreate")


def test_dates_arrive_as_text_as_they_always_did(
    pg_context: DatabaseContext,
) -> None:
    row = pg_context.database.fetchone('SELECT "DateCreate" FROM "Programs" LIMIT 1')

    assert row is not None
    assert isinstance(row["DateCreate"], str)
    assert row["DateCreate"][4] == "-" and ":" in row["DateCreate"]


# ============================================================
# Keys
# ============================================================


def test_insert_returns_the_new_key_and_continues_the_numbering(
    pg_context: DatabaseContext,
) -> None:
    artists = Repository(pg_context, "Artists")
    highest = max(r["ArtistID"] for r in artists.all())

    first = artists.insert({"Surname": "ZzzPgFirst"}, commit=True)
    second = artists.insert({"Surname": "ZzzPgSecond"}, commit=True)

    assert (first, second) == (highest + 1, highest + 2)


def test_insert_with_an_explicit_key_returns_that_key(
    pg_context: DatabaseContext,
) -> None:
    """Undo delete re-inserts a row under its original key."""

    artists = Repository(pg_context, "Artists")
    key = artists.insert({"Surname": "ZzzPgExplicit"}, commit=True)
    original = dict(artists.require(key))
    artists.delete(key, commit=True)

    assert artists.insert(original, commit=True) == key
    assert dict(artists.require(key)) == original


def test_a_table_without_a_single_key_returns_none_not_a_wrong_number(
    pg_context: DatabaseContext,
) -> None:
    sing = Repository(pg_context, "Sing")
    link = dict(sing.all(limit=1)[0])
    sing.delete({"ArtistID": link["ArtistID"], "SongID": link["SongID"]}, commit=True)

    assert sing.insert(link, commit=True) is None
    assert pg_context.database.last_insert_id is None


# ============================================================
# Errors and transactions
# ============================================================


def test_a_failed_statement_leaves_the_connection_usable(
    pg_context: DatabaseContext,
) -> None:
    db = pg_context.database

    with pytest.raises(QueryError):
        db.execute('SELECT * FROM "NoSuchTable"')

    row = db.fetchone("SELECT 1 AS ok")
    assert row is not None and row["ok"] == 1


def test_a_database_refusal_is_a_query_error_and_changes_nothing(
    pg_context: DatabaseContext,
) -> None:
    records = Repository(pg_context, "Records")
    with_tracks = pg_context.database.fetchone('SELECT "RecordID" FROM "Contain" LIMIT 1')
    assert with_tracks is not None
    before = records.count()

    with pytest.raises(QueryError):  # a foreign key still points at it
        records.delete(with_tracks["RecordID"], commit=True)

    assert records.count() == before


def test_a_transaction_block_rolls_everything_back_on_error(
    pg_context: DatabaseContext,
) -> None:
    artists = Repository(pg_context, "Artists")
    before = artists.count()

    with pytest.raises(RepositoryValidationError):
        with pg_context.database.transaction():
            artists.insert({"Surname": "ZzzPgRollback"})
            raise RepositoryValidationError("stop")

    assert artists.count() == before


def test_a_transaction_block_commits_on_success(pg_context: DatabaseContext) -> None:
    artists = Repository(pg_context, "Artists")
    before = artists.count()

    with pg_context.database.transaction():
        artists.insert({"Surname": "ZzzPgCommit"})

    assert artists.count() == before + 1


# ============================================================
# The manager itself
# ============================================================


def test_the_two_backends_are_separate_singletons() -> None:
    assert PostgresDatabaseManager() is PostgresDatabaseManager()
    assert PostgresDatabaseManager() is not DatabaseManager()


def test_the_connection_is_described_without_its_password() -> None:
    manager = PostgresDatabaseManager()
    original = manager.database
    manager.database = "postgresql://alex:s3cret-word@db.example:5433/musi"
    try:
        described = manager.database_path
    finally:
        manager.database = original

    assert "s3cret-word" not in described
    assert described == "postgresql://alex@db.example:5433/musi"


def test_integrity_check_is_ok_on_a_healthy_database(
    pg_context: DatabaseContext,
) -> None:
    assert pg_context.database.integrity_check() == "ok"


def test_integrity_check_finds_a_row_pointing_at_nothing(
    pg_context: DatabaseContext,
) -> None:
    db = pg_context.database
    assert isinstance(db, PostgresDatabaseManager)
    connection = db.connection
    assert connection is not None
    # Make the database unsound the way a bad import could: rows that point
    # at a parent that is not there, written while checks were off.
    pg_run(connection, 'ALTER TABLE "Belong" DROP CONSTRAINT IF EXISTS "fk_demo"')
    pg_run(connection, 'ALTER TABLE "Contain" DISABLE TRIGGER ALL')
    pg_run(connection, 'UPDATE "Contain" SET "SongID" = -999 WHERE ctid = (SELECT ctid FROM "Contain" LIMIT 1)')
    pg_run(connection, 'ALTER TABLE "Contain" ENABLE TRIGGER ALL')
    connection.commit()

    result = db.integrity_check()

    assert result != "ok"
    assert "Contain" in result
