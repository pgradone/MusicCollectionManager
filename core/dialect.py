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
