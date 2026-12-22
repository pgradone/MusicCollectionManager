"""
Which database backend is used, and that a test run really uses the
backend it says it does.
"""

from __future__ import annotations

import sys
from unittest.mock import patch

import pytest

import config
from core.backend import create_database_manager
from core.context import DatabaseContext
from core.database import ConnectionError, DatabaseManager
from tests.conftest import optional_import


def test_the_suite_runs_on_the_backend_it_was_asked_for() -> None:
    """Guards the whole PostgreSQL run: without this, a harness that quietly
    fell back to SQLite would report PostgreSQL as passing."""

    import os

    expected = os.environ.get("MCM_TEST_BACKEND", "sqlite").lower()
    manager = DatabaseContext().database

    if expected == "postgres":
        from core.postgres import PostgresDatabaseManager

        assert isinstance(manager, PostgresDatabaseManager)
        assert manager.dialect.name == "PostgreSQL"
    else:
        assert type(manager) is DatabaseManager
        assert manager.dialect.name == "SQLite"


def test_sqlite_is_the_default_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DATABASE_BACKEND", "sqlite")

    assert type(create_database_manager()) is DatabaseManager


def test_an_unknown_backend_is_refused_with_the_choices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "DATABASE_BACKEND", "oracle")

    with pytest.raises(ValueError, match="oracle.*sqlite, postgres"):
        create_database_manager()


def test_the_postgres_backend_says_what_to_install_when_psycopg_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "DATABASE_BACKEND", "postgres")

    with patch.dict(sys.modules, {"core.postgres": None}):
        with pytest.raises(ImportError, match="requirements-postgres.txt"):
            create_database_manager()


def test_a_missing_connection_string_is_explained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    optional_import("psycopg")
    from core.postgres import PostgresDatabaseManager

    manager = PostgresDatabaseManager()
    original = manager.database
    manager.database = ""
    try:
        with pytest.raises(ConnectionError, match="MCM_POSTGRES_DSN"):
            manager.connect()
    finally:
        manager.database = original
