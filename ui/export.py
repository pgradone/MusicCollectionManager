"""Exporting a table to CSV, Excel or PDF."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtWidgets import (
    QFileDialog,
    QMessageBox,
    QSpinBox,
    QTableWidget,
)

import config
from core.export import export_to_csv, export_to_excel, export_to_pdf
from ui.base import WindowBase


class ExportMixin(WindowBase):
    """Exporting a table to CSV, Excel or PDF."""

    def _export_table_widget(
        self,
        table_widget: QTableWidget,
        default_filename: str,
        title: str,
    ) -> None:
        """
        Export a QTableWidget to CSV, Excel, or PDF, chosen by the
        file extension the user picks in the save dialog.

        Reads directly from the widget - visible rows only, in their
        current visual (possibly sorted) order, using the current
        column headers - rather than from whatever Python-side data
        built the table. That guarantees "Export" always matches
        exactly what's on screen: an active filter_rows() search
        hides rows via setRowHidden() without touching the
        underlying data, and a header-click sort reorders the
        widget's rows without touching it either, so either kind of
        stale mismatch is avoided by not relying on that data at all.
        """

        if table_widget.rowCount() == 0:
            QMessageBox.information(self, "Export", "There is nothing to export.")
            return

        columns = []
        for col in range(table_widget.columnCount()):
            header_item = table_widget.horizontalHeaderItem(col)
            columns.append(header_item.text() if header_item is not None else f"Column{col}")

        rows: list[dict[str, Any]] = []
        for row in range(table_widget.rowCount()):
            if table_widget.isRowHidden(row):
                continue
            row_dict: dict[str, Any] = {}
            for col, column_name in enumerate(columns):
                item = table_widget.item(row, col)
                if item is not None:
                    row_dict[column_name] = item.text()
                else:
                    widget = table_widget.cellWidget(row, col)
                    if isinstance(widget, QSpinBox):
                        row_dict[column_name] = str(widget.value())
                    else:
                        row_dict[column_name] = ""
            rows.append(row_dict)

        if not rows:
            QMessageBox.information(
                self, "Export", "There is nothing visible to export."
            )
            return

        config.EXPORT_FOLDER.mkdir(parents=True, exist_ok=True)
        default_path = str(config.EXPORT_FOLDER / default_filename)

        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export",
            default_path,
            "CSV Files (*.csv);;Excel Files (*.xlsx);;PDF Files (*.pdf)",
        )
        if not filename:
            return

        path = Path(filename)
        suffix = path.suffix.lower()

        try:
            if suffix == ".csv":
                export_to_csv(rows, columns, path)
            elif suffix == ".xlsx":
                export_to_excel(rows, columns, path, sheet_title=title)
            elif suffix == ".pdf":
                export_to_pdf(rows, columns, path, title=title)
            else:
                QMessageBox.warning(
                    self,
                    "Export",
                    f"Unsupported file type: {suffix or '(none)'}. "
                    "Use .csv, .xlsx, or .pdf.",
                )
                return
        except OSError as exc:
            QMessageBox.critical(self, "Export failed", str(exc))
            return

        self.message_label.setText(f"Exported {len(rows)} row(s) to {path.name}.")
