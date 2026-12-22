"""
=========================================================
Music Collection Manager
Copy a SQLite database into PostgreSQL
=========================================================

Milestone 10A (1/N)

    python -m tools.migrate_to_postgres --sqlite Musi.db \\
        --dsn postgresql://user:password@host:5432/musi

Reads the SQLite file STRICTLY READ-ONLY (it cannot change it), creates
the same tables in PostgreSQL, copies every row, and reports everything
it had to adjust, skip or could not validate. Nothing is hidden.

What is created
  * one table per SQLite table, columns in the same order;
  * a single-column INTEGER key becomes an identity column (the next
    new row gets the highest key + 1, as in SQLite); other keys become
    ordinary primary keys;
  * INTEGER -> bigint, TEXT -> text, REAL and NUMERIC -> double
    precision (so Python still gets floats), DATETIME -> timestamp;
  * foreign keys and indexes, added after the data so loading is fast.

SQLite is loosely typed and PostgreSQL is not, so a value in the wrong
shape (text in an integer column, an empty string as a date) is
converted where that is unambiguous and set to NULL where it is not;
either way it is listed. A row whose primary key would be NULL cannot
exist in PostgreSQL and is skipped, and listed.

This is a tool, not part of the application: it is the one place
besides core/database.py that imports sqlite3.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, LiteralString, Sequence, cast

import psycopg

from core.dialect import POSTGRES

quote = POSTGRES.quote_identifier


def _run(pg: psycopg.Connection[Any], sql: str, params: Sequence[Any] | None = None) -> psycopg.Cursor[Any]:
    """Run SQL built here from quoted identifiers. psycopg's stubs want
    literal strings as an injection guard; every name in this tool's SQL is
    quoted by the dialect and every value is a parameter."""

    return pg.execute(cast(LiteralString, sql), params)

MAX_LISTED = 10  # problems listed per table in the printed report


class MigrationError(Exception):
    """The migration cannot start or cannot continue."""


# ---------------------------------------------------------------
# The SQLite schema
# ---------------------------------------------------------------


@dataclass
class ColumnDef:
    name: str
    declared_type: str
    not_null: bool
    pk_position: int  # 0 when not part of the primary key

    @property
    def pg_type(self) -> str:
        return pg_type_for(self.declared_type)


@dataclass
class ForeignKeyDef:
    columns: list[str]
    parent: str
    parent_columns: list[str]
    on_update: str
    on_delete: str


@dataclass
class IndexDef:
    name: str
    columns: list[str]
    unique: bool


@dataclass
class TableDef:
    name: str
    columns: list[ColumnDef]
    foreign_keys: list[ForeignKeyDef] = field(default_factory=list)
    indexes: list[IndexDef] = field(default_factory=list)

    @property
    def primary_key(self) -> list[str]:
        keyed = sorted((c for c in self.columns if c.pk_position), key=lambda c: c.pk_position)
        return [c.name for c in keyed]

    @property
    def identity_column(self) -> str | None:
        """A single INTEGER key fills itself in, as it does in SQLite."""

        pk = self.primary_key
        if len(pk) != 1:
            return None
        column = next(c for c in self.columns if c.name == pk[0])
        return column.name if column.pg_type == "bigint" else None


def pg_type_for(declared: str) -> str:
    """SQLite declared type -> PostgreSQL type."""

    t = declared.upper()

    if "DATETIME" in t or "TIMESTAMP" in t:
        return "timestamp"
    if t == "DATE":
        return "date"
    if "INT" in t:
        return "bigint"
    if any(word in t for word in ("CHAR", "CLOB", "TEXT")) or not t:
        return "text"
    if "BLOB" in t:
        return "bytea"
    # REAL, FLOAT, DOUBLE, NUMERIC, DECIMAL, anything else: a number.
    return "double precision"


def read_sqlite_schema(conn: sqlite3.Connection) -> list[TableDef]:
    conn.row_factory = sqlite3.Row
    names = [
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    tables: dict[str, TableDef] = {}

    for name in names:
        columns = [
            ColumnDef(r["name"], r["type"] or "", bool(r["notnull"]), r["pk"])
            for r in conn.execute(f"PRAGMA table_info({quote(name)})")
        ]
        tables[name] = TableDef(name, columns)

    for name, table in tables.items():
        groups: dict[int, list[sqlite3.Row]] = {}
        for r in conn.execute(f"PRAGMA foreign_key_list({quote(name)})"):
            groups.setdefault(r["id"], []).append(r)
        for rows in groups.values():
            rows.sort(key=lambda r: r["seq"])
            parent = rows[0]["table"]
            parent_columns = [r["to"] for r in rows]
            if any(c is None for c in parent_columns):  # "the parent's key"
                parent_columns = tables[parent].primary_key
            table.foreign_keys.append(
                ForeignKeyDef(
                    [r["from"] for r in rows],
                    parent,
                    parent_columns,
                    rows[0]["on_update"],
                    rows[0]["on_delete"],
                )
            )

        for ix in conn.execute(f"PRAGMA index_list({quote(name)})"):
            if ix["origin"] == "pk" or ix["partial"]:
                continue
            cols = [
                r["name"]
                for r in conn.execute(f"PRAGMA index_info({quote(ix['name'])})")
            ]
            if not cols or any(c is None for c in cols):
                continue  # an index on an expression
            if bool(ix["unique"]) and cols == table.primary_key:
                continue  # the key is already unique
            index_name = ix["name"]
            if index_name.startswith("sqlite_autoindex_"):
                index_name = f"uq_{name}_{'_'.join(cols)}"
            table.indexes.append(IndexDef(index_name, cols, bool(ix["unique"])))

    return list(tables.values())


# ---------------------------------------------------------------
# Value conversion: SQLite is loosely typed, PostgreSQL is not
# ---------------------------------------------------------------

OK, COERCED, FAILED = "ok", "coerced", "failed"

_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y")


def convert(value: Any, pg_type: str) -> tuple[Any, str]:
    """(value to store, OK | COERCED | FAILED). FAILED stores NULL."""

    if value is None:
        return None, OK

    if pg_type == "bigint":
        if isinstance(value, bool):
            return int(value), COERCED
        if isinstance(value, int):
            return value, OK
        if isinstance(value, float) and value.is_integer():
            return int(value), COERCED
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None, COERCED
            try:
                return int(text), COERCED
            except ValueError:
                try:
                    number = float(text)
                except ValueError:
                    return None, FAILED
                return (int(number), COERCED) if number.is_integer() else (None, FAILED)
        return None, FAILED

    if pg_type == "double precision":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # A whole number in a decimal column loses nothing: not an adjustment.
            return float(value), OK
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None, COERCED
            try:
                return float(text), COERCED
            except ValueError:
                return None, FAILED
        return None, FAILED

    if pg_type == "text":
        if isinstance(value, str):
            return value, OK
        if isinstance(value, (int, float)):
            return str(value), COERCED
        if isinstance(value, bytes):
            try:
                return value.decode("utf-8"), COERCED
            except UnicodeDecodeError:
                return None, FAILED
        return None, FAILED

    if pg_type in ("timestamp", "date"):
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None, COERCED
            for fmt in _DATE_FORMATS:
                try:
                    parsed = datetime.strptime(text, fmt)
                except ValueError:
                    continue
                status = OK if fmt == "%Y-%m-%d %H:%M:%S" and pg_type == "timestamp" else COERCED
                return (parsed.date() if pg_type == "date" else parsed), status
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None, FAILED
            return (parsed.date() if pg_type == "date" else parsed), COERCED
        return None, FAILED

    if pg_type == "bytea":
        return (value, OK) if isinstance(value, bytes) else (None, FAILED)

    return value, OK


# ---------------------------------------------------------------
# The report
# ---------------------------------------------------------------


@dataclass
class TableReport:
    name: str
    source_rows: int = 0
    copied_rows: int = 0
    coerced: int = 0
    coerced_columns: dict[str, int] = field(default_factory=dict)
    nulled: int = 0
    skipped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass
class MigrationReport:
    tables: list[TableReport] = field(default_factory=list)
    constraint_problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.constraint_problems and all(
            t.copied_rows == t.source_rows and not t.nulled and not t.skipped
            for t in self.tables
        )

    def render(self) -> str:
        out = []
        for t in self.tables:
            line = f"  {t.name:12} {t.source_rows:6} -> {t.copied_rows:6} rows"
            if t.coerced:
                detail = ", ".join(f"{c} x{n}" for c, n in t.coerced_columns.items())
                line += f" | {t.coerced} value(s) converted ({detail})"
            if t.nulled:
                line += f" | {t.nulled} value(s) set to NULL"
            if t.skipped:
                line += f" | {len(t.skipped)} row(s) skipped"
            out.append(line)
            for problem in (t.skipped + t.problems)[:MAX_LISTED]:
                out.append(f"      - {problem}")
        for problem in self.constraint_problems:
            out.append(f"  ! {problem}")
        if not self.ok:
            result = "finished - see the notes above"
        elif any(t.coerced for t in self.tables):
            result = "complete, no data lost (some values were converted, see above)"
        else:
            result = "complete, nothing adjusted"
        out.append("RESULT: " + result)
        return "\n".join(out)


# ---------------------------------------------------------------
# The migration
# ---------------------------------------------------------------


def create_table_sql(table: TableDef) -> str:
    identity = table.identity_column
    parts = []
    for c in table.columns:
        piece = f"{quote(c.name)} {c.pg_type}"
        if c.name == identity:
            piece += " GENERATED BY DEFAULT AS IDENTITY"
        elif c.not_null or c.pk_position:
            piece += " NOT NULL"
        parts.append(piece)
    if table.primary_key:
        parts.append("PRIMARY KEY (" + ", ".join(quote(c) for c in table.primary_key) + ")")
    return f"CREATE TABLE {quote(table.name)} (\n  " + ",\n  ".join(parts) + "\n)"


def migrate(
    sqlite_path: Path,
    dsn: str,
    *,
    drop_existing: bool = False,
    batch_size: int = 1000,
) -> MigrationReport:
    if not Path(sqlite_path).exists():
        raise MigrationError(f"SQLite database not found: {sqlite_path}")

    # mode=ro: this tool can read the file but never write to it.
    source = sqlite3.connect(f"file:{Path(sqlite_path).resolve().as_posix()}?mode=ro", uri=True)
    report = MigrationReport()

    try:
        schema = read_sqlite_schema(source)
        source.row_factory = None

        with psycopg.connect(dsn, autocommit=True) as pg:
            present = {
                r[0]
                for r in _run(pg, 
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema()"
                )
            }
            clash = sorted(t.name for t in schema if t.name in present)
            if clash and not drop_existing:
                raise MigrationError(
                    "The target database already has: " + ", ".join(clash)
                    + ". Use --drop to replace them."
                )
            for name in clash:
                _run(pg, f"DROP TABLE {quote(name)} CASCADE")

            for table in schema:
                _run(pg, create_table_sql(table))

            for table in schema:
                report.tables.append(_copy_table(source, pg, table, batch_size))

            for table in schema:
                for index in table.indexes:
                    unique = "UNIQUE " if index.unique else ""
                    cols = ", ".join(quote(c) for c in index.columns)
                    try:
                        _run(pg, f"CREATE {unique}INDEX {quote(index.name)} ON {quote(table.name)} ({cols})")
                    except psycopg.Error as err:
                        report.constraint_problems.append(f"index {index.name} on {table.name}: {_short(err)}")

            for table in schema:
                identity = table.identity_column
                if identity:
                    _run(pg, 
                        f"SELECT setval(pg_get_serial_sequence(%s, %s), "
                        f"COALESCE(MAX({quote(identity)}), 0) + 1, false) FROM {quote(table.name)}",
                        (quote(table.name), identity),
                    )

            for table in schema:
                for n, fk in enumerate(table.foreign_keys, start=1):
                    _add_foreign_key(pg, table, fk, n, report)
    finally:
        source.close()

    return report


def _short(err: Exception) -> str:
    return str(err).strip().splitlines()[0]


def _copy_table(source: sqlite3.Connection, pg: psycopg.Connection[Any], table: TableDef, batch_size: int) -> TableReport:
    names = [c.name for c in table.columns]
    types = [c.pg_type for c in table.columns]
    key_positions = [names.index(c) for c in table.primary_key]
    required = [i for i, c in enumerate(table.columns) if c.not_null or c.pk_position]
    report = TableReport(table.name)

    select = f"SELECT {', '.join(quote(n) for n in names)} FROM {quote(table.name)}"
    insert = (
        f"INSERT INTO {quote(table.name)} ({', '.join(quote(n) for n in names)}) "
        f"VALUES ({', '.join(['%s'] * len(names))})"
    )

    pending: list[tuple[Any, ...]] = []

    def flush() -> None:
        if pending:
            with pg.transaction():
                pg.cursor().executemany(cast(LiteralString, insert), pending)
            report.copied_rows += len(pending)
            pending.clear()

    for row in source.execute(select):
        report.source_rows += 1
        converted = []
        for i, (value, pg_t) in enumerate(zip(row, types)):
            new, status = convert(value, pg_t)
            if status == COERCED:
                report.coerced += 1
                report.coerced_columns[names[i]] = report.coerced_columns.get(names[i], 0) + 1
            elif status == FAILED:
                report.nulled += 1
                report.problems.append(f"{names[i]} = {value!r} cannot be stored as {pg_t}; set to NULL")
            converted.append(new)

        label = ", ".join(f"{names[i]}={row[i]!r}" for i in key_positions) or f"row {report.source_rows}"
        missing = [names[i] for i in required if converted[i] is None]
        if missing:
            report.skipped.append(f"{label}: required value missing ({', '.join(missing)}); row skipped")
            continue

        pending.append(tuple(converted))
        if len(pending) >= batch_size:
            flush()

    flush()
    return report


def _add_foreign_key(pg: psycopg.Connection[Any], table: TableDef, fk: ForeignKeyDef, n: int, report: MigrationReport) -> None:
    name = f"fk_{table.name}_{'_'.join(fk.columns)}_{n}"
    columns = ", ".join(quote(c) for c in fk.columns)
    parent_columns = ", ".join(quote(c) for c in fk.parent_columns)
    statement = (
        f"ALTER TABLE {quote(table.name)} ADD CONSTRAINT {quote(name)} "
        f"FOREIGN KEY ({columns}) REFERENCES {quote(fk.parent)} ({parent_columns}) "
        f"ON UPDATE {fk.on_update} ON DELETE {fk.on_delete}"
    )
    try:
        _run(pg, statement)
        return
    except psycopg.Error as err:
        first = _short(err)

    # Rows that point at a missing parent, or a parent column that is not
    # unique: keep the constraint for new data, but say what is wrong.
    try:
        _run(pg, statement + " NOT VALID")
        note = "added for new data only (existing rows not checked)"
    except psycopg.Error as err:
        report.constraint_problems.append(f"{table.name}({columns}) -> {fk.parent}: {first}; not added ({_short(err)})")
        return
    orphan_join = " AND ".join(f"p.{quote(pc)} = c.{quote(c)}" for c, pc in zip(fk.columns, fk.parent_columns))
    present = " AND ".join(f"c.{quote(c)} IS NOT NULL" for c in fk.columns)
    row = _run(pg, 
        f"SELECT COUNT(*) FROM {quote(table.name)} c WHERE {present} AND NOT EXISTS "
        f"(SELECT 1 FROM {quote(fk.parent)} p WHERE {orphan_join})"
    ).fetchone()
    report.constraint_problems.append(
        f"{table.name}({columns}) -> {fk.parent}: {row[0] if row else '?'} row(s) point at a "
        f"missing {fk.parent} row; {note}"
    )


# ---------------------------------------------------------------
# Command line
# ---------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    import config

    parser = argparse.ArgumentParser(description="Copy a SQLite database into PostgreSQL.")
    parser.add_argument("--sqlite", type=Path, default=config.DATABASE_FILE, help="the SQLite file (default: %(default)s)")
    parser.add_argument("--dsn", default=os.environ.get("MCM_POSTGRES_DSN", ""), help="PostgreSQL connection string (default: $MCM_POSTGRES_DSN)")
    parser.add_argument("--drop", action="store_true", help="replace tables that already exist in PostgreSQL")
    args = parser.parse_args(argv)

    if not args.dsn:
        parser.error("give --dsn or set MCM_POSTGRES_DSN")

    try:
        report = migrate(args.sqlite, args.dsn, drop_existing=args.drop)
    except MigrationError as err:
        print(f"Not migrated: {err}", file=sys.stderr)
        return 2

    print(report.render())
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
