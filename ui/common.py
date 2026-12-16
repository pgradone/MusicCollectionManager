"""Names shared by the window modules."""

from __future__ import annotations

import re
from typing import Any

from PySide6.QtWidgets import (
    QTableWidgetItem,
)

from core.relationships import SoftForeignKey

MAIN_TABLES = ["Artists", "Songs", "Records", "Programs", "Styles"]


# Columns that function as foreign keys in the real data but were never
# declared with a FOREIGN KEY constraint in the schema (confirmed by
# inspecting the actual table DDL). Supplied to discover_relationships()
# so the generic relationship engine can still find them.
SOFT_FOREIGN_KEYS = [
    SoftForeignKey(
        table="Records",
        column="ArtistID",
        referenced_table="Artists",
        referenced_column="ArtistID",
    ),
    SoftForeignKey(
        table="Schedule",
        column="SongID",
        referenced_table="Songs",
        referenced_column="SongID",
    ),
]


class TableItem(QTableWidgetItem):
    def __lt__(self, other):
        if isinstance(other, QTableWidgetItem):
            try:
                return float(self.text()) < float(other.text())
            except (ValueError, TypeError):
                pass
        return self.text() < other.text()


def _position_sort_key(value: Any) -> tuple[int, str]:
    """
    Sort key mirroring SQLite's old ORDER BY CAST(Position AS INTEGER),
    Position: numeric-leading values sort by that number first, with
    the raw text as a tiebreak; anything else (including the vinyl-
    side labels like "A1" that Contain actually stores) sorts as 0,
    then by its own text.
    """

    if value is None:
        return (0, "")

    text = str(value)
    match = re.match(r"^\s*[-+]?\d+", text)
    numeric = int(match.group()) if match else 0

    return (numeric, text)
