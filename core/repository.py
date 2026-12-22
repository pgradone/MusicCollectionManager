"""
=========================================================
Music Collection Manager
Generic Metadata-Aware Repository
=========================================================

Milestone 2A

Provides generic CRUD operations for SQLite tables using
the metadata discovered by SchemaManager.

Design goals
------------
* Do not duplicate CRUD code for every table.
* Respect single and composite primary keys.
* Validate table and column names against the loaded schema.
* Quote SQLite identifiers safely.
* Use parameterized SQL values.
* Keep transaction control in DatabaseManager.
* Do not contain any PySide6/UI code.

Compatible with Python 3.14 and Pylance Strict.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.context import DatabaseContext
from core.database import DatabaseError, QueryError
from core.dialect import SQLITE, SqlDialect
from core.schema import TableInfo


# =========================================================
# Exceptions
# =========================================================


class RepositoryError(DatabaseError):
    """Base exception for repository operations."""


class RepositoryValidationError(RepositoryError):
    """Raised when repository input does not match the schema."""


class RecordNotFoundError(RepositoryError):
    """Raised when an expected database record does not exist."""


class PrimaryKeyError(RepositoryValidationError):
    """Raised when primary-key information is invalid."""


# =========================================================
# Repository
# =========================================================


class Repository:
    """
    Generic metadata-aware repository for one SQLite table.

    The repository does not own a database connection.

    It uses DatabaseContext, which provides:
        context.database -> DatabaseManager
        context.schema   -> SchemaManager
    """

    def __init__(
        self,
        context: DatabaseContext,
        table_name: str,
        dialect: SqlDialect | None = None,
    ) -> None:
        self.context = context
        self.db = context.database
        self.schema = context.schema

        # The SQL spelling comes from the database in use unless a
        # dialect is given (a test can pass its own).
        self.dialect: SqlDialect = (
            dialect
            if dialect is not None
            else getattr(self.db, "dialect", SQLITE)
        )

        if not self.schema.loaded:
            self.schema.load()

        self.table: TableInfo = self.schema.get_table(table_name)

    # =====================================================
    # Basic metadata
    # =====================================================

    @property
    def table_name(self) -> str:
        """Return the actual SQLite table name."""

        return self.table.name

    @property
    def columns(self) -> list[str]:
        """Return column names in SQLite declaration order."""

        return [
            column.name
            for column in self.table.columns
        ]

    @property
    def primary_key_columns(self) -> list[str]:
        """Return all primary-key column names."""

        return [
            column.name
            for column in self.table.primary_key_columns
        ]

    @property
    def is_composite_key(self) -> bool:
        """Return True when the table has a composite primary key."""

        return self.table.is_composite_primary_key

    @property
    def foreign_key_columns(self) -> list[str]:
        """Return columns participating in foreign keys."""

        return [
            foreign_key.column
            for foreign_key in self.table.foreign_keys
        ]

    @property
    def row_count(self) -> int:
        """Return the current number of rows."""

        return self.count()

    # =====================================================
    # Ordering
    # =====================================================

    def _order_sql(
        self,
        order_by: str | Sequence[str] | None,
        descending: bool,
    ) -> str:
        """
        The ORDER BY clause ("" when no ordering was asked for).

        Rows that tie on the requested columns would otherwise come back
        in whatever order the database happens to use - SQLite's
        insertion order, PostgreSQL's physical order - so the primary key
        is added as a last sort key. Among equal titles or surnames the
        order is then the key order, the same on every database, instead
        of an accident of how the rows were once inserted.
        """

        if order_by is None:
            return ""

        order_columns = [order_by] if isinstance(order_by, str) else list(order_by)

        self._validate_order_columns(order_columns)

        direction = "DESC" if descending else "ASC"
        actual = [self._actual_column_name(column) for column in order_columns]

        keys = []
        for name in actual:
            column = self.table.column(name)
            keys.append(
                self.dialect.order_expression(
                    self._quote_identifier(name),
                    column.data_type if column is not None else "",
                )
            )

        sql = " ORDER BY " + ", ".join(keys) + f" {direction}"

        key = self.primary_key_columns
        if len(key) == 1 and key[0] not in actual:
            sql += f", {self._quote_identifier(key[0])} ASC"

        return sql

    # =====================================================
    # SQL dialect: paging
    # =====================================================

    def _paging_sql(
        self,
        limit: int | None,
        offset: int | None,
        first_position: int,
    ) -> tuple[str, list[Any]]:
        """
        Check limit and offset, then let the dialect write the clause.
        """

        if limit is not None and limit < 0:
            raise RepositoryValidationError("limit cannot be negative.")

        if offset is not None and offset < 0:
            raise RepositoryValidationError("offset cannot be negative.")

        return self.dialect.paging(limit, offset, first_position)

    # =====================================================
    # Identifier handling
    # =====================================================

    def _quote_identifier(self, identifier: str) -> str:
        """
        Quote an identifier for this database.

        Identifiers cannot be passed as SQL parameters, so table and
        column names must be validated and quoted separately from
        values. The checking is here; how a name is quoted is the
        dialect's business.
        """

        if not identifier:
            raise RepositoryValidationError("Identifier cannot be empty.")

        return self.dialect.quote_identifier(identifier)

    # -----------------------------------------------------

    def _validate_columns(
        self,
        values: Mapping[str, Any],
    ) -> None:
        """
        Ensure every supplied column exists in this table.
        """

        known_columns = {
            column.casefold()
            for column in self.columns
        }

        for column in values:
            if column.casefold() not in known_columns:
                raise RepositoryValidationError(
                    f"Unknown column '{column}' "
                    f"for table '{self.table_name}'."
                )

    # -----------------------------------------------------

    def _actual_column_name(
        self,
        column_name: str,
    ) -> str:
        """
        Return the schema's actual column spelling.

        SQLite column lookup is case-insensitive, but using
        the actual declared name keeps generated SQL clear.
        """

        column = self.table.column(column_name)

        if column is None:
            raise RepositoryValidationError(
                f"Unknown column '{column_name}' "
                f"for table '{self.table_name}'."
            )

        return column.name

    # =====================================================
    # Primary-key handling
    # =====================================================

    def _normalise_key(
        self,
        key: Any,
    ) -> dict[str, Any]:
        """
        Convert a primary-key argument into a dictionary.

        Supported forms
        ----------------
        Single primary key:

            repository.get(123)

        or:

            repository.get({"ArtistID": 123})

        Composite primary key:

            repository.get({
                "ProgramID": 10,
                "Position": 3,
            })

        or:

            repository.get((10, 3))
        """

        primary_keys = self.primary_key_columns

        if not primary_keys:
            raise PrimaryKeyError(
                f"Table '{self.table_name}' has no primary key."
            )

        # Dictionary form
        if isinstance(key, Mapping):
            result: dict[str, Any] = {}

            supplied = {
                name.casefold(): value
                for name, value in key.items()
            }

            for primary_key in primary_keys:
                lookup = primary_key.casefold()

                if lookup not in supplied:
                    raise PrimaryKeyError(
                        f"Missing primary-key value "
                        f"'{primary_key}'."
                    )

                result[primary_key] = supplied[lookup]

            return result

        # Single scalar form
        if len(primary_keys) == 1:
            return {
                primary_keys[0]: key,
            }

        # Composite sequence form
        if isinstance(key, Sequence) and not isinstance(
            key,
            (str, bytes, bytearray),
        ):
            if len(key) != len(primary_keys):
                raise PrimaryKeyError(
                    f"Table '{self.table_name}' requires "
                    f"{len(primary_keys)} primary-key values; "
                    f"received {len(key)}."
                )

            return dict(
                zip(
                    primary_keys,
                    key,
                )
            )

        raise PrimaryKeyError(
            f"Invalid primary key for table "
            f"'{self.table_name}'."
        )

    # -----------------------------------------------------

    def _where_primary_key(
        self,
        key: Any,
        first_position: int = 1,
    ) -> tuple[str, tuple[Any, ...]]:
        """
        Build a WHERE clause for a primary key.

        Returns:
            SQL WHERE fragment
            parameter tuple
        """

        key_values = self._normalise_key(key)

        clauses: list[str] = []
        parameters: list[Any] = []

        for column_name, value in key_values.items():
            quoted = self._quote_identifier(
                self._actual_column_name(column_name)
            )

            if value is None:
                clauses.append(
                    f"{quoted} IS NULL"
                )
            else:
                clauses.append(
                    f"{quoted} = {self.dialect.placeholder(first_position + len(parameters))}"
                )
                parameters.append(value)

        return (
            " AND ".join(clauses),
            tuple(parameters),
        )

    # =====================================================
    # READ
    # =====================================================

    def all(
        self,
        *,
        order_by: str | Sequence[str] | None = None,
        descending: bool = False,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Return all rows.

        Args:
            order_by:
                Optional column name or sequence of column names.

            descending:
                Apply DESC ordering when True.

            limit:
                Optional maximum number of rows to return.

            offset:
                Optional number of rows to skip. Requires SQLite
                to receive a LIMIT clause, so an unbounded
                ``LIMIT -1`` is added automatically when ``limit``
                is not also given.

        Returns:
            List of ordinary dictionaries.
        """

        sql = (
            f"SELECT * FROM "
            f"{self._quote_identifier(self.table_name)}"
        )

        parameters: list[Any] = []

        sql += self._order_sql(order_by, descending)

        paging_sql, paging_parameters = self._paging_sql(limit, offset, len(parameters) + 1)
        sql += paging_sql
        parameters.extend(paging_parameters)

        rows = self.db.fetchall(
            sql,
            tuple(parameters),
        )

        return [
            self._row_to_dict(row)
            for row in rows
        ]

    # -----------------------------------------------------

    def find(
        self,
        filters: Mapping[str, Any] | None = None,
        *,
        order_by: str | Sequence[str] | None = None,
        descending: bool = False,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Return rows matching equality filters.

        Example:

            repository.find({
                "StyleID": 4,
            })
        """

        if filters is None:
            filters = {}

        self._validate_columns(filters)

        sql = (
            f"SELECT * FROM "
            f"{self._quote_identifier(self.table_name)}"
        )

        clauses: list[str] = []
        parameters: list[Any] = []

        for column_name, value in filters.items():
            actual_name = self._actual_column_name(
                column_name
            )

            quoted = self._quote_identifier(actual_name)

            if value is None:
                clauses.append(
                    f"{quoted} IS NULL"
                )
            else:
                clauses.append(
                    f"{quoted} = {self.dialect.placeholder(len(parameters) + 1)}"
                )
                parameters.append(value)

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        sql += self._order_sql(order_by, descending)

        paging_sql, paging_parameters = self._paging_sql(limit, offset, len(parameters) + 1)
        sql += paging_sql
        parameters.extend(paging_parameters)

        rows = self.db.fetchall(
            sql,
            tuple(parameters),
        )

        return [
            self._row_to_dict(row)
            for row in rows
        ]

    # -----------------------------------------------------

    def get(
        self,
        key: Any,
    ) -> dict[str, Any] | None:
        """
        Return one row by primary key.

        Returns None when the record does not exist.
        """

        where_sql, parameters = self._where_primary_key(
            key
        )

        sql = (
            f"SELECT * FROM "
            f"{self._quote_identifier(self.table_name)} "
            f"WHERE {where_sql}"
        )

        row = self.db.fetchone(
            sql,
            parameters,
        )

        if row is None:
            return None

        return self._row_to_dict(row)

    # -----------------------------------------------------

    def require(
        self,
        key: Any,
    ) -> dict[str, Any]:
        """
        Return one row by primary key.

        Raises RecordNotFoundError when absent.
        """

        row = self.get(key)

        if row is None:
            raise RecordNotFoundError(
                f"Record not found in table "
                f"'{self.table_name}'."
            )

        return row

    # -----------------------------------------------------

    def count(
        self,
        filters: Mapping[str, Any] | None = None,
    ) -> int:
        """Return the number of matching rows."""

        if filters is None:
            filters = {}

        self._validate_columns(filters)

        sql = (
            f"SELECT COUNT(*) AS total "
            f"FROM {self._quote_identifier(self.table_name)}"
        )

        clauses: list[str] = []
        parameters: list[Any] = []

        for column_name, value in filters.items():
            quoted = self._quote_identifier(
                self._actual_column_name(column_name)
            )

            if value is None:
                clauses.append(
                    f"{quoted} IS NULL"
                )
            else:
                clauses.append(
                    f"{quoted} = {self.dialect.placeholder(len(parameters) + 1)}"
                )
                parameters.append(value)

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)

        row = self.db.fetchone(
            sql,
            tuple(parameters),
        )

        if row is None:
            return 0

        return int(row["total"])

    # =====================================================
    # CREATE
    # =====================================================

    def insert(
        self,
        values: Mapping[str, Any],
        *,
        commit: bool = False,
    ) -> Any:
        """
        Insert one row.

        Args:
            values:
                Mapping of column names to values.

            commit:
                When True, commit immediately.

        Returns:
            SQLite last_insert_rowid() when available.

        Notes:
            For tables with manually supplied primary keys,
            the returned rowid should not be treated as the
            primary-key value unless the table actually uses
            INTEGER PRIMARY KEY semantics.
        """

        if not values:
            raise RepositoryValidationError(
                "Insert requires at least one value."
            )

        self._validate_columns(values)

        columns: list[str] = []
        parameters: list[Any] = []

        for column_name, value in values.items():
            columns.append(
                self._actual_column_name(column_name)
            )
            parameters.append(value)

        quoted_columns = ", ".join(
            self._quote_identifier(column)
            for column in columns
        )

        placeholders = ", ".join(
            self.dialect.placeholder(position)
            for position in range(1, len(parameters) + 1)
        )

        sql = (
            f"INSERT INTO "
            f"{self._quote_identifier(self.table_name)} "
            f"({quoted_columns}) "
            f"VALUES ({placeholders})"
        )

        returning = self.dialect.returning_clause(self.primary_key_columns)

        try:
            if returning:
                # The database hands back the new key itself (PostgreSQL).
                row = self.db.fetchone(sql + returning, tuple(parameters))

                if commit:
                    self.db.commit()

                if row is None:
                    return None

                return row[self.primary_key_columns[0]]

            self.db.execute(
                sql,
                tuple(parameters),
            )

            if commit:
                self.db.commit()

        except QueryError:
            raise

        return self.db.last_insert_id

    # =====================================================
    # UPDATE
    # =====================================================

    def update(
        self,
        key: Any,
        values: Mapping[str, Any],
        *,
        commit: bool = False,
    ) -> bool:
        """
        Update one row identified by its primary key.

        Returns:
            True when a row was updated.
            False when no matching row exists.
        """

        if not values:
            raise RepositoryValidationError(
                "Update requires at least one value."
            )

        self._validate_columns(values)

        key_values = self._normalise_key(key)

        # Do not silently allow PK changes through this method.
        primary_key_names = {
            name.casefold()
            for name in self.primary_key_columns
        }

        for column_name in values:
            if column_name.casefold() in primary_key_names:
                raise RepositoryValidationError(
                    "Primary-key columns cannot be changed "
                    "by Repository.update()."
                )

        assignments: list[str] = []
        parameters: list[Any] = []

        for column_name, value in values.items():
            actual_name = self._actual_column_name(
                column_name
            )

            assignments.append(
                f"{self._quote_identifier(actual_name)} = "
                f"{self.dialect.placeholder(len(parameters) + 1)}"
            )

            parameters.append(value)

        where_sql, key_parameters = (
            self._where_primary_key(
                key_values, first_position=len(parameters) + 1
            )
        )

        parameters.extend(key_parameters)

        sql = (
            f"UPDATE "
            f"{self._quote_identifier(self.table_name)} "
            f"SET {', '.join(assignments)} "
            f"WHERE {where_sql}"
        )

        cursor = self.db.execute(
            sql,
            tuple(parameters),
        )

        if commit:
            self.db.commit()

        return cursor.rowcount > 0

    # =====================================================
    # DELETE
    # =====================================================

    def delete(
        self,
        key: Any,
        *,
        commit: bool = False,
    ) -> bool:
        """
        Delete one row identified by its primary key.

        Returns:
            True when a row was deleted.
            False when no matching row existed.

        SQLite foreign-key enforcement is controlled by
        DatabaseManager. Integrity errors are allowed to
        propagate as QueryError.
        """

        where_sql, parameters = self._where_primary_key(
            key
        )

        sql = (
            f"DELETE FROM "
            f"{self._quote_identifier(self.table_name)} "
            f"WHERE {where_sql}"
        )

        cursor = self.db.execute(
            sql,
            parameters,
        )

        if commit:
            self.db.commit()

        return cursor.rowcount > 0

    # =====================================================
    # Utility operations
    # =====================================================

    def exists(
        self,
        key: Any,
    ) -> bool:
        """Return True when a primary-key record exists."""

        return self.get(key) is not None

    # -----------------------------------------------------

    def primary_key_for(
        self,
        row: Mapping[str, Any],
    ) -> dict[str, Any]:
        """
        Extract the complete primary key from a row.

        Useful for UI code that receives a row dictionary.
        """

        self._validate_columns(row)

        result: dict[str, Any] = {}

        for column_name in self.primary_key_columns:
            if column_name not in row:
                # Case-insensitive fallback.
                found = False

                for supplied_name, value in row.items():
                    if (
                        supplied_name.casefold()
                        == column_name.casefold()
                    ):
                        result[column_name] = value
                        found = True
                        break

                if not found:
                    raise PrimaryKeyError(
                        f"Row does not contain primary-key "
                        f"column '{column_name}'."
                    )
            else:
                result[column_name] = row[column_name]

        return result

    # -----------------------------------------------------

    def foreign_key_targets(
        self,
        column_name: str,
    ) -> list[tuple[str, str]]:
        """
        Return foreign-key targets for a column.

        Returns:
            List of (table, column) pairs.
        """

        actual_name = self._actual_column_name(
            column_name
        )

        return [
            (
                foreign_key.referenced_table,
                foreign_key.referenced_column,
            )
            for foreign_key in self.table.foreign_keys
            if (
                foreign_key.column.casefold()
                == actual_name.casefold()
            )
        ]

    # =====================================================
    # Internal helpers
    # =====================================================

    def _validate_order_columns(
        self,
        columns: Sequence[str],
    ) -> None:
        """Validate ORDER BY columns against the schema."""

        known_columns = {
            column.casefold()
            for column in self.columns
        }

        for column in columns:
            if column.casefold() not in known_columns:
                raise RepositoryValidationError(
                    f"Unknown ORDER BY column '{column}' "
                    f"for table '{self.table_name}'."
                )

    # -----------------------------------------------------

    @staticmethod
    def _row_to_dict(
        row: Any,
    ) -> dict[str, Any]:
        """Convert a database row to a normal dictionary."""

        if hasattr(row, "keys"):
            return {
                str(key): row[key]
                for key in row.keys()
            }

        if isinstance(row, Mapping):
            return dict(row)

        raise RepositoryError(
            "Database returned an unsupported row type."
        )


# =========================================================
# Convenience factory
# =========================================================


def repository_for(
    context: DatabaseContext,
    table_name: str,
) -> Repository:
    """
    Create a Repository for a table.

    This small factory is useful for future service and UI
    code where the table name is selected dynamically.
    """

    return Repository(
        context=context,
        table_name=table_name,
    )
