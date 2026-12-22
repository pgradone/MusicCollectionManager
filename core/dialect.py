"""
=========================================================
Music Collection Manager
SQL Dialect
=========================================================

Milestone 8B (1/N)

The few facts about SQL syntax that differ between databases, kept
together so that supporting another database means writing another
SqlDialect instead of searching the repository for SQL text.

Three things differ and nothing else is needed today:

* how a value placeholder is written,
* how an identifier (a table or column name) is quoted,
* how a LIMIT / OFFSET clause is written.

A DatabaseManager declares the dialect of its database in its
`dialect` attribute, and Repository asks it. This module imports no
database driver.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any


class SqlDialect(ABC):
    """How one database spells the SQL the repository generates."""

    name: str

    @abstractmethod
    def placeholder(self, position: int) -> str:
        """
        The placeholder for the value at `position` (counting from 1)
        among all the values of one statement. A style that does not
        number its placeholders, such as '?', ignores the position; a
        numbered style (Oracle's ':1', ':2') needs it.
        """

    @abstractmethod
    def quote_identifier(self, identifier: str) -> str:
        """Quote a table or column name. It has already been checked
        for being empty."""

    @abstractmethod
    def paging(
        self,
        limit: int | None,
        offset: int | None,
        first_position: int,
    ) -> tuple[str, list[Any]]:
        """
        The clause that limits and/or skips rows, and the values it
        needs. Its placeholders are numbered from `first_position`.
        `limit` and `offset` are None or already known to be >= 0.
        Returns ("", []) when both are None.
        """

    def returning_clause(self, primary_key_columns: Sequence[str]) -> str:
        """
        Text to append to an INSERT so the database hands back the new
        row's key, or "" when it reports the key another way (SQLite:
        last_insert_rowid()). Only meaningful for a single-column key.
        """

        return ""

    def order_expression(self, quoted_column: str, data_type: str) -> str:
        """
        How a column is written in an ORDER BY. The application sorts text
        by its bytes (what SQLite does); a dialect whose database would
        otherwise sort by the server's language rules says so here.
        """

        return quoted_column


class SqliteDialect(SqlDialect):
    """SQLite: '?' placeholders, "double quoted" names, LIMIT / OFFSET."""

    name = "SQLite"

    def placeholder(self, position: int) -> str:
        return "?"

    def quote_identifier(self, identifier: str) -> str:
        escaped = identifier.replace('"', '""')

        return f'"{escaped}"'

    def paging(
        self,
        limit: int | None,
        offset: int | None,
        first_position: int,
    ) -> tuple[str, list[Any]]:
        """
        ``LIMIT n OFFSET m``. SQLite will not accept an OFFSET without
        a LIMIT, so when only an offset is given an unbounded
        ``LIMIT -1`` is added. (Oracle would write ``OFFSET m ROWS
        FETCH NEXT n ROWS ONLY``.)
        """

        sql = ""
        parameters: list[Any] = []

        if limit is not None:
            sql += f" LIMIT {self.placeholder(first_position)}"
            parameters.append(limit)

        if offset is not None:
            if limit is None:
                sql += " LIMIT -1"

            sql += (
                f" OFFSET "
                f"{self.placeholder(first_position + len(parameters))}"
            )
            parameters.append(offset)

        return sql, parameters


SQLITE = SqliteDialect()


class PostgresDialect(SqlDialect):
    """PostgreSQL: '%s' placeholders, "double quoted" names, standard
    LIMIT / OFFSET, and RETURNING to learn a new row's key."""

    name = "PostgreSQL"

    def placeholder(self, position: int) -> str:
        # psycopg's "format" style: positional and not numbered. (A literal
        # percent sign in generated SQL would have to be doubled; the
        # repository writes none.)
        return "%s"

    def quote_identifier(self, identifier: str) -> str:
        escaped = identifier.replace('"', '""')

        return f'"{escaped}"'

    def paging(
        self,
        limit: int | None,
        offset: int | None,
        first_position: int,
    ) -> tuple[str, list[Any]]:
        """``LIMIT n OFFSET m``; PostgreSQL accepts an OFFSET on its own."""

        sql = ""
        parameters: list[Any] = []

        if limit is not None:
            sql += f" LIMIT {self.placeholder(first_position)}"
            parameters.append(limit)

        if offset is not None:
            sql += (
                f" OFFSET "
                f"{self.placeholder(first_position + len(parameters))}"
            )
            parameters.append(offset)

        return sql, parameters

    def returning_clause(self, primary_key_columns: Sequence[str]) -> str:
        if len(primary_key_columns) != 1:
            return ""

        return f" RETURNING {self.quote_identifier(primary_key_columns[0])}"

    def order_expression(self, quoted_column: str, data_type: str) -> str:
        # A PostgreSQL server sorts text by its own language rules
        # ("apple" before "Banana"); SQLite compares bytes. "C" is the
        # byte order and exists in every PostgreSQL, so lists come out
        # the same on both whatever the server's locale.
        if data_type.upper() == "TEXT":
            return f'{quoted_column} COLLATE "C"'

        return quoted_column


POSTGRES = PostgresDialect()
