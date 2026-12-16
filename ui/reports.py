"""The Reports tab."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from services.report_service import ReportService
from ui.base import WindowBase
from ui.common import TableItem


@dataclass(frozen=True, slots=True)
class ReportDefinition:
    """
    UI-level metadata for one ReportService report: which method to
    call, what to label it, and which table/column a row's primary
    key belongs to (for double-click navigation back to Browse).
    """

    method_name: str
    title: str
    target_table: str
    target_pk: str


# Curated from the legacy Musi.accdb's saved queries (confirmed via
# its object catalog) - see services/report_service.py.
REPORT_DEFINITIONS: list[ReportDefinition] = [
    ReportDefinition(
        "songs_without_artists", "Songs without an Artist", "Songs", "SongID"
    ),
    ReportDefinition(
        "songs_without_records", "Songs not on any Record", "Songs", "SongID"
    ),
    ReportDefinition(
        "artists_without_songs", "Artists without a Song", "Artists", "ArtistID"
    ),
    ReportDefinition(
        "records_without_songs", "Records without a Song", "Records", "RecordID"
    ),
    ReportDefinition(
        "duplicate_artists", "Possible duplicate Artists", "Artists", "ArtistID"
    ),
    ReportDefinition(
        "songs_sung_by_many_artists",
        "Songs sung by multiple Artists",
        "Songs",
        "SongID",
    ),
]


class ReportsMixin(WindowBase):
    """The Reports tab."""

    def _build_reports_tab(self) -> QWidget:
        widget = QWidget()
        self._reports_widget = widget
        layout = QVBoxLayout(widget)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Report:"))
        self._report_combo = QComboBox()
        for definition in REPORT_DEFINITIONS:
            self._report_combo.addItem(definition.title, definition.method_name)
        controls.addWidget(self._report_combo, 1)

        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self._run_selected_report)
        controls.addWidget(refresh_btn)

        self._reports_export_button = QPushButton("Export")
        self._reports_export_button.clicked.connect(
            lambda: self._export_table_widget(
                self._report_table,
                "report.csv",
                self._report_combo.currentText() or "Report",
            )
        )
        controls.addWidget(self._reports_export_button)
        layout.addLayout(controls)

        self._report_combo.currentIndexChanged.connect(self._run_selected_report)

        self._report_summary_label = QLabel("")
        layout.addWidget(self._report_summary_label)

        self._report_table = QTableWidget()
        self._report_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._report_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._report_table.setSortingEnabled(True)
        self._report_table.cellDoubleClicked.connect(
            self._on_report_row_double_clicked
        )
        layout.addWidget(self._report_table)

        return widget

    def _current_report_definition(self) -> ReportDefinition | None:
        method_name = self._report_combo.currentData()
        if not method_name:
            return None
        return next(
            (d for d in REPORT_DEFINITIONS if d.method_name == method_name),
            None,
        )

    def _run_selected_report(self) -> None:
        if not self.context.started:
            return

        definition = self._current_report_definition()
        if definition is None:
            return

        reports = ReportService(self.context)
        method = getattr(reports, definition.method_name)
        raw_result = method()

        rows, columns = self._flatten_report_result(definition, raw_result)

        self._report_table.setSortingEnabled(False)
        self._report_table.setColumnCount(len(columns))
        self._report_table.setHorizontalHeaderLabels(columns)
        self._report_table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            for col_idx, col_name in enumerate(columns):
                value = row.get(col_name)
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._report_table.setItem(row_idx, col_idx, item)
        self._report_table.resizeColumnsToContents()
        self._report_table.setSortingEnabled(True)

        self._report_summary_label.setText(f"{len(rows)} row(s)")

    def _on_report_row_double_clicked(self, row: int, _column: int) -> None:
        definition = self._current_report_definition()
        if definition is None:
            return
        self._navigate_to_record(
            definition.target_table, definition.target_pk, self._report_table, row
        )

    @staticmethod
    def _flatten_report_result(
        definition: ReportDefinition, raw_result: Any
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """
        Convert a ReportService result into a uniform (rows, columns)
        shape ready for generic table display. Most reports already
        return list[dict] as-is; duplicate_artists (groups of rows)
        and songs_sung_by_many_artists (rows with a nested artist
        list) need flattening first.
        """

        if definition.method_name == "duplicate_artists":
            rows: list[dict[str, Any]] = []
            for group_index, group in enumerate(raw_result, start=1):
                for artist in group:
                    rows.append(
                        {
                            "Group": group_index,
                            "ArtistID": artist["ArtistID"],
                            "Name": artist["Name"],
                            "Surname": artist["Surname"],
                        }
                    )
            return rows, ["Group", "ArtistID", "Name", "Surname"]

        if definition.method_name == "songs_sung_by_many_artists":
            rows = []
            for song in raw_result:
                artist_names = ", ".join(
                    f"{artist['Name']} {artist['Surname']}".strip()
                    if artist["Name"]
                    else str(artist["Surname"])
                    for artist in song["artists"]
                )
                rows.append(
                    {
                        "SongID": song["SongID"],
                        "Title": song["Title"],
                        "BPM": song["BPM"],
                        "Year": song["Year"],
                        "Artists": artist_names,
                    }
                )
            return rows, ["SongID", "Title", "BPM", "Year", "Artists"]

        if not raw_result:
            return [], []

        columns = list(raw_result[0].keys())
        return raw_result, columns
