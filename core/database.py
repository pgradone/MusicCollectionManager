"""
=========================================================
Music Collection Manager
Database Manager
=========================================================

Author : OpenAI / ChatGPT

This module provides the ONLY access point to the SQLite
database.

No other part of the application should import sqlite3.

Responsibilities

    • Open / close database
    • Execute SQL
    • Transactions
    • Query logging
    • Timing
    • Schema access
    • Context manager support

"""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod
import logging
import time

from pathlib import Path
from types import TracebackType
from typing import Any
from typing import Optional
from typing import Sequence

import config
from core.dialect import SQLITE, SqlDialect


class DatabaseError(Exception):
    """Base database exception."""


class ConnectionError(DatabaseError):
    """Cannot connect to database."""


class QueryError(DatabaseError):
    """SQL execution error."""


class BaseDatabaseManager(ABC):
    """
    What every database backend shares: one instance per backend, the
    context-manager and transaction wrappers, query timing, and the
    schema questions that can be answered from columns() and
    foreign_keys().

    A backend supplies the methods marked @abstractmethod below and a
    `dialect`. Rows returned by fetchone/fetchall and the schema methods
    can be indexed by column name.
    """

    _instance = None

    # The SQL this database speaks; Repository asks for it.
    dialect: SqlDialect

    database: Any
    connected: bool
    logger: logging.Logger

    # ---- what a backend must provide --------------------------------

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def commit(self) -> None: ...

    @abstractmethod
    def rollback(self) -> None: ...

    @abstractmethod
    def begin(self) -> None: ...

    @abstractmethod
    def execute(
        self, sql: str, parameters: Sequence[Any] | None = None
    ) -> Any:
        """Run one statement and return a cursor (rowcount, fetchone, fetchall)."""

    @abstractmethod
    def executemany(
        self, sql: str, values: Sequence[Sequence[Any]]
    ) -> None: ...

    @abstractmethod
    def tables(self) -> list[str]: ...

    @abstractmethod
    def columns(self, table: str) -> list[Any]:
        """Rows with: cid, name, type, notnull, dflt_value, pk (1-based
        position within the primary key, 0 when not part of it)."""

    @abstractmethod
    def foreign_keys(self, table: str) -> list[Any]:
        """Rows with: id, seq, table, from, to, on_update, on_delete, match."""

    @abstractmethod
    def indexes(self, table: str) -> list[Any]:
        """Rows with: seq, name, unique, origin, partial."""

    @abstractmethod
    def table_exists(self, table: str) -> bool: ...

    @abstractmethod
    def count(self, table: str) -> int: ...

    @abstractmethod
    def exists(self, table: str, pk_name: str, value: Any) -> bool: ...

    @abstractmethod
    def integrity_check(self) -> Any:
        """Whether the database is sound: "ok" when it is, otherwise a short
        description of the first problem found. What "sound" means is the
        backend's own (SQLite checks its file; PostgreSQL checks foreign
        keys), so only "ok" is portable."""

    @property
    @abstractmethod
    def last_insert_id(self) -> Any:
        """The key of the row just inserted, where the database can say;
        None where it cannot (the repository then uses RETURNING)."""

    def __new__(cls):
        # Each backend is its own singleton: look in this class only, so a
        # subclass never picks up its parent's instance.
        instance = cls.__dict__.get("_instance")
        if instance is None:
            instance = super().__new__(cls)
            cls._instance = instance
        return instance

    def __enter__(self) -> "BaseDatabaseManager":

        self.connect()

        return self

    def __exit__(
        self,
        exc_type: Optional[type[BaseException]],
        exc_val: Optional[BaseException],
        exc_tb: Optional[TracebackType]
    ) -> None:

        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.disconnect()

    def _timer(self) -> float:

        return time.perf_counter()

    def _log_query(
        self,
        sql: str,
        elapsed: float
    ) -> None:

        self.logger.debug(
            "%.3f ms | %s",
            elapsed * 1000,
            sql.replace("\n", " ")
        )

    def fetchone(
        self,
        sql: str,
        parameters: Sequence[Any] | None = None
    ) -> Any | None:

        return self.execute(
            sql,
            parameters
        ).fetchone()

    def fetchall(
        self,
        sql: str,
        parameters: Sequence[Any] | None = None
    ) -> list[Any]:

        return self.execute(
            sql,
            parameters
        ).fetchall()

    class _Transaction:
        """
        Internal transaction context manager.

        Usage:
            with db.transaction():
                ...
        """

        def __init__(self, db: "BaseDatabaseManager"):
            self.db = db

        def __enter__(self) -> "BaseDatabaseManager":
            self.db.begin()
            return self.db

        def __exit__(
            self,
            exc_type: Optional[type[BaseException]],
            exc_val: Optional[BaseException],
            exc_tb: Optional[TracebackType]
        ) -> bool:

            if exc_type is None:
                self.db.commit()
            else:
                self.db.rollback()

            # propagate any exception
            return False

    def transaction(self) -> "DatabaseManager._Transaction":
        """
        Returns a transaction context manager.
        """

        return BaseDatabaseManager._Transaction(self)

    def primary_key(self, table: str) -> Optional[str]:

        for column in self.columns(table):

            if column["pk"]:
                return column["name"]

        return None

    def referenced_by(self, table: str) -> list[tuple[str, Any]]:

        references: list[tuple[str, Any]] = []

        for candidate in self.tables():

            for fk in self.foreign_keys(candidate):

                if fk["table"].upper() == table.upper():
                    references.append((candidate, fk))

        return references

    def is_association_table(self, table: str) -> bool:

        foreign_keys = self.foreign_keys(table)

        if len(foreign_keys) != 2:
            return False

        primary_keys = [column["name"] for column in self.columns(table) if column["pk"]]
        key_columns = [fk["from"] for fk in foreign_keys]

        return set(primary_keys) == set(key_columns)

    @property
    def database_path(self) -> str:

        return str(self.database)


class DatabaseManager(BaseDatabaseManager):
    """
    Singleton SQLite manager.

    There should only ever be ONE instance of this class.
    """

    _instance = None

    # The SQL this database speaks; Repository asks for it.
    dialect: SqlDialect = SQLITE

    # --------------------------------------------------

    def __init__(self):

        if hasattr(self, "_initialised"):

            return

        self._initialised = True

        self.database: Path = config.DATABASE_FILE

        self.connection: Optional[sqlite3.Connection] = None

        self.cursor: Optional[sqlite3.Cursor] = None

        self.connected = False

        self.logger = logging.getLogger("Database")

    # --------------------------------------------------
    # Connection
    # --------------------------------------------------

    def connect(self) -> None:

        """
        Connect to SQLite.
        """

        if self.connected:

            return

        if not self.database.exists():

            raise ConnectionError(
                f"Database not found:\n{self.database}"
            )

        self.logger.info(
            "Opening database %s",
            self.database
        )

        try:

            self.connection = sqlite3.connect(
                self.database,
                detect_types=sqlite3.PARSE_DECLTYPES,
            )

            self.connection.row_factory = sqlite3.Row

            self.cursor = self.connection.cursor()

            #
            # IMPORTANT
            #

            self.cursor.execute(
                "PRAGMA foreign_keys = ON"
            )

            self.connected = True

            self.logger.info("Connected.")

        except sqlite3.Error as err:

            raise ConnectionError(str(err))

    # --------------------------------------------------

    def disconnect(self) -> None:

        """
        Close database.
        """

        if not self.connected:
            return

        assert self.connection is not None

        self.connection.close()

        self.connected = False

        self.logger.info("Disconnected.")

    # --------------------------------------------------

    def commit(self) -> None:

        if self.connection is not None:

            self.connection.commit()

    # --------------------------------------------------

    def rollback(self) -> None:

        if self.connection is not None:

            self.connection.rollback()

    # --------------------------------------------------

    def begin(self) -> None:

        self.execute("BEGIN")

    # --------------------------------------------------
    # SQL execution
    # --------------------------------------------------

    def execute(
        self,
        sql: str,
        parameters: Sequence[Any] | None = None
    ) -> sqlite3.Cursor:

        """
        Execute one SQL statement.

        Returns the cursor.
        """

        if not self.connected:

            self.connect()

        assert self.cursor is not None

        if parameters is None:

            parameters = ()

        start = self._timer()

        try:

            cursor = self.cursor.execute(
                sql,
                tuple(parameters)
            )

        except sqlite3.Error as err:

            self.logger.exception(sql)

            raise QueryError(str(err))

        elapsed = self._timer() - start

        self._log_query(sql, elapsed)

        return cursor

    # --------------------------------------------------

    def executemany(
        self,
        sql: str,
        values: Sequence[Sequence[Any]]
    ) -> None:

        if not self.connected:

            self.connect()

        assert self.cursor is not None

        start = self._timer()

        try:

            self.cursor.executemany(
                sql,
                values
            )

        except sqlite3.Error as err:

            raise QueryError(str(err))

        elapsed = self._timer() - start

        self._log_query(sql, elapsed)

    # --------------------------------------------------
    # Schema information
    # --------------------------------------------------

    def tables(self) -> list[str]:
        """
        Return all user tables.
        """

        rows = self.fetchall(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='table'
              AND name NOT LIKE 'sqlite_%'
            ORDER BY name
            """
        )

        return [row["name"] for row in rows]

    # --------------------------------------------------

    def columns(self, table: str) -> list[sqlite3.Row]:

        return self.fetchall(
            f"PRAGMA table_info([{table}])"
        )

    # --------------------------------------------------

    def foreign_keys(self, table: str) -> list[sqlite3.Row]:

        return self.fetchall(
            f"PRAGMA foreign_key_list([{table}])"
        )

    # --------------------------------------------------

    def indexes(self, table: str) -> list[sqlite3.Row]:

        return self.fetchall(
            f"PRAGMA index_list([{table}])"
        )

    # --------------------------------------------------

    def table_exists(self, table: str) -> bool:

        row = self.fetchone(
            """
            SELECT name
            FROM sqlite_master
            WHERE type='table'
            AND name=?
            """,
            (table,)
        )

        return row is not None

    # --------------------------------------------------
    # Generic helpers
    # --------------------------------------------------

    def count(self, table: str) -> int:

        row = self.fetchone(
            f"SELECT COUNT(*) AS total FROM [{table}]"
        )

        assert row is not None

        return int(row["total"])

    # --------------------------------------------------

    def exists(
        self,
        table: str,
        pk_name: str,
        value: Any
    ) -> bool:

        row = self.fetchone(
            f"""
            SELECT 1
            FROM [{table}]
            WHERE [{pk_name}] = ?
            LIMIT 1
            """,
            (value,)
        )

        return row is not None

    # --------------------------------------------------

    @property
    def last_insert_id(self) -> int:

        row = self.fetchone(
            "SELECT last_insert_rowid() AS id"
        )

        assert row is not None

        return row["id"]

    # --------------------------------------------------
    # Maintenance
    # --------------------------------------------------

    def integrity_check(self) -> Any:
        """
        Ask SQLite whether the database file is sound (PRAGMA
        integrity_check). Returns "ok" when it is. SQLite-specific:
        another database would need its own check. The repository
        tests use it to confirm a database is still healthy after
        their operations.
        """

        row = self.fetchone(
            "PRAGMA integrity_check"
        )

        assert row is not None

        return row[0]
 
