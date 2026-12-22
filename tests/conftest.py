"""
pytest configuration.

Normally the suite runs on SQLite. Set MCM_TEST_BACKEND=postgres and the
SAME tests run on PostgreSQL instead:

    MCM_TEST_BACKEND=postgres python -m pytest -q

For that run the production database and the CRUD test database are copied
into PostgreSQL with tools/migrate_to_postgres.py, and the application is
pointed at those copies. Which PostgreSQL:

  * by default a throwaway server started by `pgserver`
    (pip install -r requirements-pgserver.txt; it is not published for every
    platform), or
  * a server that is already running, if MCM_TEST_POSTGRES_ADMIN_DSN is set
    to a connection string for a user who may create databases, e.g.
    postgresql://postgres:password@localhost:5432/postgres
    The tests then create databases whose names start with "mcm_test_" and
    drop them again. Use a development server, not one that matters. The tests still say
`database.database = TEST_DATABASE` (a SQLite file path); the harness
manager below turns that path into the PostgreSQL copy of that file.

Tests that are about SQLite itself (files, PRAGMAs, the sqlite3 module)
carry the `sqlite_only` marker and are skipped on PostgreSQL.
"""

from __future__ import annotations

import importlib
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, LiteralString, cast

import pytest

BACKEND = os.environ.get("MCM_TEST_BACKEND", "sqlite").strip().lower()
ROOT = Path(__file__).resolve().parents[1]


def optional_import(name: str, *, module_level: bool = False) -> Any:
    """
    Import an optional package, or skip. A package that is installed but
    cannot be used (psycopg without its libpq library raises a plain
    ImportError, not "module not found") skips too; pytest.importorskip
    would turn that into an error.
    """

    try:
        return importlib.import_module(name)
    except ImportError as exc:
        pytest.skip(f"{name} is not usable: {exc}", allow_module_level=module_level)


def pytest_configure(config: pytest.Config) -> None:
    # pgserver's helper library complains on a headless Linux machine that
    # has no XDG_RUNTIME_DIR; it says nothing about this application.
    config.addinivalue_line("filterwarnings", "ignore:XDG_RUNTIME_DIR is not set")
    config.addinivalue_line(
        "markers", "sqlite_only: about SQLite itself; skipped on PostgreSQL"
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if BACKEND != "postgres":
        return

    skip = pytest.mark.skip(reason="about SQLite itself")
    for item in items:
        if "sqlite_only" in item.keywords:
            item.add_marker(skip)


# ----------------------------------------------------------------
# Which PostgreSQL the PostgreSQL tests use
# ----------------------------------------------------------------

TEST_DATABASE_PREFIX = "mcm_test_"


def pg_run(connection: Any, sql: str, params: Any = None) -> Any:
    """Run SQL a test built itself (psycopg's stubs want literals)."""

    return connection.execute(cast(LiteralString, sql), params)


class ExistingServer:
    """A PostgreSQL server that is already running."""

    def __init__(self, admin_dsn: str) -> None:
        self._admin_dsn = admin_dsn

    def get_uri(self) -> str:
        return self._admin_dsn

    def cleanup(self) -> None:
        pass  # not ours to stop


def start_postgres_server() -> Any:
    """The server for this test run: the one named by
    MCM_TEST_POSTGRES_ADMIN_DSN, else a throwaway one from pgserver."""

    optional_import("psycopg")
    admin_dsn = os.environ.get("MCM_TEST_POSTGRES_ADMIN_DSN", "").strip()

    if admin_dsn:
        import psycopg

        try:
            psycopg.connect(admin_dsn, connect_timeout=10).close()
        except psycopg.Error as exc:
            pytest.fail(
                "MCM_TEST_POSTGRES_ADMIN_DSN is set but that server cannot "
                f"be used: {exc}"
            )

        return ExistingServer(admin_dsn)

    pgserver = optional_import("pgserver")

    return pgserver.get_server(tempfile.mkdtemp(prefix="mcm_pgtest_"))


def dsn_for_database(admin_dsn: str, name: str) -> str:
    """The same server and login, a different database."""

    from psycopg.conninfo import make_conninfo

    return make_conninfo(admin_dsn, dbname=name)


def create_database(admin_dsn: str, name: str) -> None:
    import psycopg

    assert name.startswith(TEST_DATABASE_PREFIX), name  # never touch another database

    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        pg_run(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        pg_run(admin, f'CREATE DATABASE "{name}"')


def drop_database(admin_dsn: str, name: str) -> None:
    import psycopg

    assert name.startswith(TEST_DATABASE_PREFIX), name

    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        pg_run(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


if BACKEND == "postgres":

    @pytest.fixture(scope="session", autouse=True)
    def postgres_backend() -> Iterator[None]:
        import config
        import core.postgres as postgres_module
        from core.postgres import PostgresDatabaseManager
        from tools.migrate_to_postgres import migrate

        server = start_postgres_server()
        admin_dsn = server.get_uri()

        copies = {
            (ROOT / "Musi.db").resolve(): TEST_DATABASE_PREFIX + "prod",
            (ROOT / "tests" / "Musi_crud_test.db").resolve(): TEST_DATABASE_PREFIX + "crud",
        }
        dsn_for_path: dict[Path, str] = {}
        created: list[str] = []
        try:
            for path, name in copies.items():
                create_database(admin_dsn, name)
                created.append(name)
                dsn = dsn_for_database(admin_dsn, name)
                report = migrate(path, dsn)
                assert report.ok or report.tables, report.render()
                dsn_for_path[path] = dsn

            class HarnessPostgresManager(PostgresDatabaseManager):
                """Accepts a SQLite file path where a connection string goes,
                and uses the PostgreSQL copy of that file."""

                @property
                def database(self) -> Any:  # type: ignore[override]  # pyright: ignore[reportIncompatibleVariableOverride]
                    return self._dsn

                @database.setter
                def database(self, value: Any) -> None:  # pyright: ignore[reportIncompatibleVariableOverride]
                    if isinstance(value, Path):
                        value = dsn_for_path.get(value.resolve(), str(value))
                    self._dsn = value

            previous = (
                config.DATABASE_BACKEND,
                config.POSTGRES_DSN,
                postgres_module.PostgresDatabaseManager,
            )
            config.DATABASE_BACKEND = "postgres"
            config.POSTGRES_DSN = dsn_for_path[(ROOT / "Musi.db").resolve()]
            postgres_module.PostgresDatabaseManager = HarnessPostgresManager  # type: ignore[misc]

            try:
                yield
            finally:
                (
                    config.DATABASE_BACKEND,
                    config.POSTGRES_DSN,
                    postgres_module.PostgresDatabaseManager,
                ) = previous  # type: ignore[misc]
        finally:
            for name in created:
                drop_database(admin_dsn, name)
            server.cleanup()


# ----------------------------------------------------------------
# Throwaway PostgreSQL databases for the tests of the PostgreSQL
# backend itself. They work in either MCM_TEST_BACKEND mode and are
# skipped when no PostgreSQL is available.
# ----------------------------------------------------------------


@pytest.fixture(scope="session")
def pg_server() -> Iterator[Any]:
    server = start_postgres_server()
    try:
        yield server
    finally:
        server.cleanup()


@pytest.fixture()
def pg_dsn(pg_server: Any) -> Iterator[str]:
    """A connection string for a new, empty database."""

    import uuid

    name = TEST_DATABASE_PREFIX + uuid.uuid4().hex[:10]
    admin_dsn = pg_server.get_uri()

    create_database(admin_dsn, name)

    try:
        yield dsn_for_database(admin_dsn, name)
    finally:
        drop_database(admin_dsn, name)
