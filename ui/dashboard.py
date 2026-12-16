"""The Dashboard tab."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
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


class DashboardMixin(WindowBase):
    """The Dashboard tab."""

    def _build_dashboard_tab(self) -> QWidget:
        widget = QWidget()
        self._dashboard_widget = widget
        layout = QVBoxLayout(widget)

        top_row = QHBoxLayout()
        top_row.addStretch(1)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self._refresh_dashboard)
        top_row.addWidget(refresh_btn)
        layout.addLayout(top_row)

        form = QFormLayout()
        self._dashboard_labels: dict[str, QLabel] = {}
        for key, caption in [
            ("counts", "Collection size"),
            ("average_bpm", "Average BPM"),
            ("collection_value", "Current collection value"),
            ("sold_value", "Sold value"),
            ("missing_metadata", "Missing metadata"),
        ]:
            label = QLabel("-")
            label.setWordWrap(True)
            self._dashboard_labels[key] = label
            form.addRow(caption + ":", label)
        layout.addLayout(form)

        layout.addWidget(QLabel("Recently created Programs:"))
        self._dashboard_recent_table = QTableWidget()
        self._dashboard_recent_table.setColumnCount(3)
        self._dashboard_recent_table.setHorizontalHeaderLabels(
            ["ProgramID", "ProgName", "DateCreate"]
        )
        self._dashboard_recent_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self._dashboard_recent_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._dashboard_recent_table.cellDoubleClicked.connect(
            lambda r, c: self._navigate_to_record(
                "Programs", "ProgramID", self._dashboard_recent_table, r
            )
        )
        layout.addWidget(self._dashboard_recent_table)

        return widget

    def _refresh_dashboard(self) -> None:
        if not self.context.started:
            return

        reports = ReportService(self.context)
        stats = reports.dashboard_stats()

        self._dashboard_labels["counts"].setText(
            f"{stats.artist_count} Artists, {stats.song_count} Songs, "
            f"{stats.record_count} Records, {stats.program_count} Programs, "
            f"{stats.style_count} Styles"
        )

        if stats.average_bpm is not None:
            self._dashboard_labels["average_bpm"].setText(
                f"{stats.average_bpm:.1f} "
                f"(from {stats.songs_with_bpm} songs with BPM set)"
            )
        else:
            self._dashboard_labels["average_bpm"].setText(
                "No songs have BPM set"
            )

        self._dashboard_labels["collection_value"].setText(
            f"\u20ac{stats.collection_value_eur:,.2f} across "
            f"{stats.unsold_record_count} unsold records"
        )
        self._dashboard_labels["sold_value"].setText(
            f"\u20ac{stats.sold_value_eur:,.2f} across "
            f"{stats.sold_record_count} sold records"
        )
        self._dashboard_labels["missing_metadata"].setText(
            f"{stats.songs_missing_bpm} songs missing BPM, "
            f"{stats.songs_missing_year} songs missing Year, "
            f"{stats.records_missing_artist} records missing an Artist"
        )

        recent = stats.recently_added_programs
        self._dashboard_recent_table.setRowCount(len(recent))
        for row_idx, program in enumerate(recent):
            for col_idx, col_name in enumerate(
                ["ProgramID", "ProgName", "DateCreate"]
            ):
                value = program.get(col_name)
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._dashboard_recent_table.setItem(row_idx, col_idx, item)
        self._dashboard_recent_table.resizeColumnsToContents()
