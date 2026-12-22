"""
=========================================================
Music Collection Manager
PostgreSQL Database Manager
=========================================================

Milestone 10A (1/N)

The PostgreSQL backend. It provides what the rest of the application
expects of a database (see BaseDatabaseManager) and nothing more:

* rows that can be indexed by column name (psycopg's dict rows);
* the schema, reported in the vocabulary the application already
  understands - SQLite's. The form picks its widgets by looking for
  "date", "int" or "real" inside a column's type, so PostgreSQL's
  "timestamp without time zone" is reported as DATETIME, "bigint" as
  INTEGER, and so on;
* date and time values handed over as text ("1997-07-11 23:00:00"), as
  they always were, rather than as Python datetime objects;
* a failed statement leaves the connection usable, as in SQLite.
  PostgreSQL otherwise refuses every later statement until a rollback.

This is the only module that imports psycopg, and it is imported only
when the PostgreSQL backend is chosen (see core/backend.py).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, Optional

import psycopg
from psycopg.adapt import Loader
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row

import config
from core.database import BaseDatabaseManager, ConnectionError, QueryError
from core.dialect import POSTGRES, SqlDialect

# PostgreSQL type name (information_schema.columns.data_type) -> the name
# the application's form and relationship code recognise.
_LOGICAL_TYPES = {
    "smallint": "INTEGER",
    "integer": "INTEGER",
    "bigint": "INTEGER",
    "real": "REAL",
    "double precision": "REAL",
    "numeric": "NUMERIC",
    "text": "TEXT",
    "character varying": "TEXT",
    "character": "TEXT",
    "timestamp without time zone": "DATETIME",
    "timestamp with time zone": "DATETIME",
    "date": "DATE",
    "boolean": "INTEGER",
}

_FK_ACTIONS = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


class _TextLoader(Loader):
    """Hand a date or time over as the text PostgreSQL sends."""

    def load(self, data: Any) -> str:
        return bytes(data).decode()


class PostgresDatabaseManager(BaseDatabaseManager):
    """Singleton PostgreSQL manager."""

    _instance = None

    dialect: SqlDialect = POSTGRES

    def __init__(self) -> None:
        if hasattr(self, "_initialised"):
            return

        self._initialised = True

        # A connection string, e.g. "postgresql://user:pass@host/dbname".
        self.database: str = config.POSTGRES_DSN
        self.connection: Optional[psycopg.Connection[Any]] = None
        self.connected = False
        self.logger = logging.getLogger("Database")

        # True inside `with database.transaction():`
        self._in_transaction_block = False

    # --------------------------------------------------
    # Connection
    # --------------------------------------------------

    @property
    def database_path(self) -> str:
        """The connection described without its password."""

        try:
            parts = conninfo_to_dict(self.database)
        except psycopg.Error:
            return "postgresql"

        host = parts.get("host", "localhost")
        port = parts.get("port")
        where = f"{host}:{port}" if port else str(host)

        return (
            f"postgresql://{parts.get('user', '')}@{where}"
            f"/{parts.get('dbname', '')}"
        )

    def connect(self) -> None:
        if self.connected:
            return

        if not self.database:
            raise ConnectionError(
                "No PostgreSQL connection string is configured. "
                "Set MCM_POSTGRES_DSN."
            )

        self.logger.info("Opening PostgreSQL database %s", self.database_path)

        try:
            connection = psycopg.Connection[DictRow].connect(
                self.database, row_factory=dict_row
            )

            for type_name in ("timestamp", "timestamptz", "date"):
                connection.adapters.register_loader(type_name, _TextLoader)

            self.connection = connection
            self.connected = True
            self.logger.info("Connected.")

        except psycopg.Error as err:
            raise ConnectionError(str(err))

    def disconnect(self) -> None:
        if not self.connected:
            return

        assert self.connection is not None

        self.connection.close()
        self.connected = False
        self._in_transaction_block = False
        self.logger.info("Disconnected.")

    def commit(self) -> None:
        self._in_transaction_block = False

        if self.connection is not None:
            self.connection.commit()

    def rollback(self) -> None:
        self._in_transaction_block = False

        if self.connection is not None:
            self.connection.rollback()

    def begin(self) -> None:
        # psycopg opens a transaction at the first statement; this only
        # records that an explicit block is open.
        self._in_transaction_block = True

    # --------------------------------------------------
    # SQL execution
    # --------------------------------------------------

    def execute(
        self, sql: str, parameters: Sequence[Any] | None = None
    ) -> psycopg.Cursor[Any]:
        if not self.connected:
            self.connect()

        assert self.connection is not None

        cursor = self.connection.cursor()
        values = tuple(parameters) if parameters else None
        start = self._timer()

        try:
            cursor.execute(sql, values)  # type: ignore[arg-type]

        except psycopg.Error as err:
            self.logger.exception(sql)

            # After an error PostgreSQL refuses everything until a rollback.
            # Outside an explicit transaction block nobody else will do it,
            # so do it here: the connection stays usable, as it is in SQLite.
            if not self._in_transaction_block:
                self.connection.rollback()

            raise QueryError(str(err))

        self._log_query(sql, self._timer() - start)

        return cursor

    def executemany(
        self, sql: str, values: Sequence[Sequence[Any]]
    ) -> None:
        if not self.connected:
            self.connect()

        assert self.connection is not None

        cursor = self.connection.cursor()

        try:
            cursor.executemany(sql, values)  # type: ignore[arg-type]

        except psycopg.Error as err:
            if not self._in_transaction_block:
                self.connection.rollback()

            raise QueryError(str(err))

    # --------------------------------------------------
    # Schema, in the vocabulary the application understands
    # --------------------------------------------------

    def tables(self) -> list[str]:
        rows = self.fetchall(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND table_type = 'BASE TABLE' ORDER BY table_name"
        )

        return [row["table_name"] for row in rows]

    def columns(self, table: str) -> list[Any]:
        rows = self.fetchall(
            """
            SELECT c.ordinal_position - 1 AS cid,
                   c.column_name AS name,
                   c.data_type AS type,
                   CASE WHEN c.is_nullable = 'NO' THEN 1 ELSE 0 END AS notnull,
                   CASE WHEN c.is_identity = 'YES' THEN NULL
                        ELSE c.column_default END AS dflt_value,
                   COALESCE(k.ordinal_position, 0) AS pk
              FROM information_schema.columns c
              LEFT JOIN (
                    SELECT kcu.column_name, kcu.ordinal_position
                      FROM information_schema.table_constraints tc
                      JOIN information_schema.key_column_usage kcu
                        ON tc.constraint_name = kcu.constraint_name
                       AND tc.table_schema = kcu.table_schema
                       AND tc.table_name = kcu.table_name
                     WHERE tc.constraint_type = 'PRIMARY KEY'
                       AND tc.table_schema = current_schema()
                       AND tc.table_name = %s
              ) k ON k.column_name = c.column_name
             WHERE c.table_schema = current_schema()
               AND c.table_name = %s
             ORDER BY c.ordinal_position
            """,
            (table, table),
        )

        for row in rows:
            declared = row["type"]
            row["type"] = _LOGICAL_TYPES.get(declared, str(declared).upper())

        return rows

    def foreign_keys(self, table: str) -> list[Any]:
        rows = self.fetchall(
            """
            SELECT con.oid AS constraint_oid,
                   a.attname AS "from",
                   refcl.relname AS "table",
                   refa.attname AS "to",
                   k.ord - 1 AS seq,
                   con.confupdtype AS on_update,
                   con.confdeltype AS on_delete
              FROM pg_constraint con
              JOIN pg_class cl ON cl.oid = con.conrelid
              JOIN pg_namespace ns ON ns.oid = cl.relnamespace
              JOIN pg_class refcl ON refcl.oid = con.confrelid
             CROSS JOIN LATERAL unnest(con.conkey, con.confkey)
                         WITH ORDINALITY AS k(attnum, refattnum, ord)
              JOIN pg_attribute a
                ON a.attrelid = con.conrelid AND a.attnum = k.attnum
              JOIN pg_attribute refa
                ON refa.attrelid = con.confrelid AND refa.attnum = k.refattnum
             WHERE con.contype = 'f'
               AND ns.nspname = current_schema()
               AND cl.relname = %s
             ORDER BY con.oid, k.ord
            """,
            (table,),
        )

        constraint_ids: dict[Any, int] = {}

        for row in rows:
            row["id"] = constraint_ids.setdefault(
                row.pop("constraint_oid"), len(constraint_ids)
            )
            row["on_update"] = _FK_ACTIONS.get(row["on_update"], "NO ACTION")
            row["on_delete"] = _FK_ACTIONS.get(row["on_delete"], "NO ACTION")
            row["match"] = "NONE"

        return rows

    def indexes(self, table: str) -> list[Any]:
        rows = self.fetchall(
            """
            SELECT ic.relname AS name,
                   i.indisunique AS "unique",
                   CASE WHEN i.indisprimary THEN 'pk'
                        WHEN EXISTS (SELECT 1 FROM pg_constraint c
                                      WHERE c.conindid = i.indexrelid
                                        AND c.contype = 'u') THEN 'u'
                        ELSE 'c' END AS origin,
                   (i.indpred IS NOT NULL) AS partial
              FROM pg_index i
              JOIN pg_class ic ON ic.oid = i.indexrelid
              JOIN pg_class tc ON tc.oid = i.indrelid
              JOIN pg_namespace ns ON ns.oid = tc.relnamespace
             WHERE ns.nspname = current_schema()
               AND tc.relname = %s
             ORDER BY ic.relname
            """,
            (table,),
        )

        for sequence, row in enumerate(rows):
            row["seq"] = sequence
            row["unique"] = int(bool(row["unique"]))
            row["partial"] = int(bool(row["partial"]))

        return rows

    def table_exists(self, table: str) -> bool:
        row = self.fetchone(
            "SELECT 1 AS found FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        )

        return row is not None

    def count(self, table: str) -> int:
        quoted = self.dialect.quote_identifier(table)
        row = self.fetchone(f"SELECT COUNT(*) AS total FROM {quoted}")

        return int(row["total"]) if row else 0

    def exists(self, table: str, pk_name: str, value: Any) -> bool:
        row = self.fetchone(
            f"SELECT 1 AS found FROM {self.dialect.quote_identifier(table)} "
            f"WHERE {self.dialect.quote_identifier(pk_name)} = %s",
            (value,),
        )

        return row is not None

    def integrity_check(self) -> Any:
        """
        "ok" when every table can be read and no declared foreign key has
        a row pointing at a parent that is not there. PostgreSQL enforces
        foreign keys itself, so a problem here means a constraint was
        added without being validated.
        """

        for table in self.tables():
            quoted = self.dialect.quote_identifier(table)

            try:
                self.fetchone(f"SELECT 1 FROM {quoted} LIMIT 1")
            except QueryError as err:
                return f"table {table} cannot be read: {err}"

            groups: dict[int, list[Any]] = {}
            for fk in self.foreign_keys(table):
                groups.setdefault(fk["id"], []).append(fk)

            for parts in groups.values():
                parent = self.dialect.quote_identifier(parts[0]["table"])
                join = " AND ".join(
                    f"p.{self.dialect.quote_identifier(f['to'])} = "
                    f"c.{self.dialect.quote_identifier(f['from'])}"
                    for f in parts
                )
                present = " AND ".join(
                    f"c.{self.dialect.quote_identifier(f['from'])} IS NOT NULL"
                    for f in parts
                )
                orphan = self.fetchone(
                    f"SELECT 1 AS found FROM {quoted} c "
                    f"WHERE {present} AND NOT EXISTS "
                    f"(SELECT 1 FROM {parent} p WHERE {join}) LIMIT 1"
                )

                if orphan is not None:
                    columns = ", ".join(f["from"] for f in parts)
                    return (
                        f"{table}({columns}) has rows whose "
                        f"{parts[0]['table']} row does not exist"
                    )

        return "ok"

    @property
    def last_insert_id(self) -> Any:
        # PostgreSQL has no session-wide "last row id". The repository asks
        # for it with RETURNING instead (see SqlDialect.returning_clause).
        return None
