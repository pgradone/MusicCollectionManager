"""
=========================================================
Music Collection Manager
Choosing the database backend
=========================================================

Milestone 10A (1/N)

The one place that knows which database managers exist. Everything
else asks for "the database" and gets the one config.DATABASE_BACKEND
names. The PostgreSQL manager (and the psycopg driver it needs) is
imported only when it is chosen, so the SQLite application needs
nothing extra installed.
"""

from __future__ import annotations

import config
from core.database import BaseDatabaseManager, DatabaseManager

BACKENDS = ("sqlite", "postgres")


def create_database_manager() -> BaseDatabaseManager:
    """The database manager for config.DATABASE_BACKEND."""

    backend = config.DATABASE_BACKEND

    if backend == "sqlite":
        return DatabaseManager()

    if backend in ("postgres", "postgresql"):
        try:
            from core.postgres import PostgresDatabaseManager
        except ImportError as exc:
            raise ImportError(
                "The PostgreSQL backend needs the psycopg package: "
                "pip install -r requirements-postgres.txt"
            ) from exc

        return PostgresDatabaseManager()

    raise ValueError(
        f"Unknown database backend {backend!r}; "
        f"use one of: {', '.join(BACKENDS)}."
    )
