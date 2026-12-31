"""
=========================================================
Music Collection Manager
A read-only copy of the database for Microsoft Access
=========================================================

Milestone 11A (1/N)

    python -m tools.snapshot_for_access

Makes a copy of Musi.db (by default exports/Musi_for_Access.db) that
Microsoft Access can link to through the SQLite ODBC driver, to look at
the data with Access's tables and queries. The copy is:

* taken with SQLite's own backup, so it is complete and consistent even
  while the application has the database open;
* checked before it replaces anything (integrity check, and every table
  has the same number of rows as the original);
* marked read-only, so a stray edit in Access cannot change it, and
  certainly cannot reach the real database or bypass the checks the
  application makes (pass --writable to leave it editable);
* written in SQLite's ordinary journal mode, which a read-only file needs
  (a file in WAL mode cannot be opened read-only).

The original is opened read-only and is never changed. To refresh the
copy, run the command again; Access must not be using the file at that
moment (close the linked tables, or Access).
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import stat
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


class SnapshotError(Exception):
    """The snapshot could not be made; nothing was replaced."""


@dataclass
class SnapshotResult:
    path: Path
    tables: dict[str, int]
    size: int
    read_only: bool


def _tables(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]


def _row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        for name in _tables(connection)
    }


def make_snapshot(source: Path, out: Path, *, writable: bool = False) -> SnapshotResult:
    source, out = Path(source), Path(out)

    if not source.exists():
        raise SnapshotError(f"Database not found: {source}")

    if source.resolve() == out.resolve():
        raise SnapshotError("The copy cannot replace the original.")

    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(out.name + ".tmp")
    temporary.unlink(missing_ok=True)

    # Every connection is closed explicitly. `with sqlite3.connect(...)` only
    # commits; it leaves the connection open, and Windows will not replace a
    # file that is still open (SQLite does not allow it), so the next refresh
    # would be refused.
    try:
        # mode=ro: the original can be read but never written.
        with closing(
            sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)
        ) as original, closing(sqlite3.connect(temporary)) as copy:
            original.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
            copy.commit()

            problem = copy.execute("PRAGMA integrity_check").fetchone()[0]
            if problem != "ok":
                raise SnapshotError(f"The copy failed its integrity check: {problem}")

            wanted, got = _row_counts(original), _row_counts(copy)
            if wanted != got:
                raise SnapshotError("The copy does not match the original (row counts differ).")
    except sqlite3.Error as exc:
        temporary.unlink(missing_ok=True)
        raise SnapshotError(f"Could not copy the database: {exc}") from exc
    except SnapshotError:
        temporary.unlink(missing_ok=True)
        raise

    try:
        if out.exists():
            os.chmod(out, stat.S_IREAD | stat.S_IWRITE)  # a refresh replaces a read-only copy
        os.replace(temporary, out)
    except PermissionError as exc:
        temporary.unlink(missing_ok=True)
        raise SnapshotError(
            f"{out} is in use. Close Access (or its linked tables) and run this again."
        ) from exc

    if not writable:
        os.chmod(out, stat.S_IREAD)

    with closing(
        sqlite3.connect(f"file:{out.resolve().as_posix()}?mode=ro", uri=True)
    ) as check:
        tables = _row_counts(check)

    return SnapshotResult(out, tables, out.stat().st_size, not writable)


def main(argv: Sequence[str] | None = None) -> int:
    import config

    parser = argparse.ArgumentParser(description="Make a read-only copy of the database for Microsoft Access.")
    parser.add_argument("--sqlite", type=Path, default=config.DATABASE_FILE, help="the database (default: %(default)s)")
    parser.add_argument("--out", type=Path, default=config.EXPORT_FOLDER / "Musi_for_Access.db", help="the copy to make (default: %(default)s)")
    parser.add_argument("--writable", action="store_true", help="leave the copy editable instead of read-only")
    args = parser.parse_args(argv)

    try:
        result = make_snapshot(args.sqlite, args.out, writable=args.writable)
    except SnapshotError as err:
        print(f"No copy made: {err}", file=sys.stderr)
        return 2

    for name, rows in result.tables.items():
        print(f"  {name:10} {rows:6} rows")
    print(f"Copy: {result.path}  ({result.size // 1024} KB, {'read-only' if result.read_only else 'editable'})")
    print("Link Access to this file; run the command again to refresh it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
