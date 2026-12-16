"""The Search tab."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from services.search_service import SearchResult, SearchService
from ui.base import WindowBase
from ui.common import TableItem


def _search_result_display(result: SearchResult) -> str:
    """
    A short, human-readable one-line summary of a search result,
    tailored per entity type since each table's interesting columns
    differ - e.g. an Artist's Surname/Name vs a Song's Title/Year.
    """

    row = result.row

    if result.table == "Artists":
        surname = row.get("Surname") or ""
        name = row.get("Name")
        return f"{surname}, {name}" if name else surname

    if result.table == "Songs":
        title = row.get("Title") or ""
        year = row.get("Year")
        return f"{title} ({year})" if year else title

    if result.table == "Records":
        return row.get("Title") or ""

    if result.table == "Programs":
        return row.get("ProgName") or ""

    if result.table == "Styles":
        return row.get("Label") or ""

    return ""


class SearchMixin(WindowBase):
    """The Search tab."""

    def _build_search_tab(self) -> QWidget:
        widget = QWidget()
        self._search_widget = widget
        layout = QVBoxLayout(widget)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Search:"))
        self._global_search_box = QLineEdit()
        self._global_search_box.setPlaceholderText(
            "Search Artists, Songs, Records, Programs, Styles..."
        )
        self._global_search_box.returnPressed.connect(self._run_global_search)
        controls.addWidget(self._global_search_box, 1)

        search_btn = QPushButton("Search")
        search_btn.clicked.connect(self._run_global_search)
        controls.addWidget(search_btn)

        self._search_export_button = QPushButton("Export")
        self._search_export_button.clicked.connect(
            lambda: self._export_table_widget(
                self._search_table, "search_results.csv", "Search Results"
            )
        )
        controls.addWidget(self._search_export_button)
        layout.addLayout(controls)

        self._search_summary_label = QLabel(
            "Type something and press Enter, or click Search."
        )
        layout.addWidget(self._search_summary_label)

        self._search_table = QTableWidget()
        self._search_table.setColumnCount(3)
        self._search_table.setHorizontalHeaderLabels(["Table", "Match", "ID"])
        self._search_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._search_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._search_table.setSortingEnabled(True)
        self._search_table.cellDoubleClicked.connect(
            self._on_search_row_double_clicked
        )
        layout.addWidget(self._search_table)

        return widget

    def _run_global_search(self) -> None:
        if not self.context.started:
            return

        query = self._global_search_box.text()
        search = SearchService(self.context)
        results = search.search(query)
        self._last_search_results = results

        self._search_table.setSortingEnabled(False)
        self._search_table.setRowCount(len(results))
        for row_idx, result in enumerate(results):
            values = [
                result.table,
                _search_result_display(result),
                str(result.primary_key_value),
            ]
            for col_idx, value in enumerate(values):
                item = TableItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._search_table.setItem(row_idx, col_idx, item)
        self._search_table.resizeColumnsToContents()
        self._search_table.setSortingEnabled(True)

        if query.strip():
            self._search_summary_label.setText(
                f"{len(results)} result(s) for \"{query.strip()}\""
            )
        else:
            self._search_summary_label.setText(
                "Type something and press Enter, or click Search."
            )

    def _on_search_row_double_clicked(self, row: int, _column: int) -> None:
        if row < 0 or row >= len(self._last_search_results):
            return
        result = self._last_search_results[row]
        self._navigate_to_related_value(
            result.table, result.primary_key_column, str(result.primary_key_value)
        )
