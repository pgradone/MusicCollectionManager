"""A program's Schedule, and the programs that schedule a song."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetSelectionRange,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseError
from core.repository import RecordNotFoundError, repository_for
from services.program_service import ProgramService, ProgramValidationError
from services.song_service import SongService
from ui.base import WindowBase
from ui.common import TableItem

logger = logging.getLogger(__name__)


class ScheduleMixin(WindowBase):
    """A program's Schedule, and the programs that schedule a song."""

    def _build_schedule_subform(self, program_id: Any) -> QWidget:
        columns = ["Position", "SongID", "Song_Artist", "Record", "BPM", "Year"]

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(QLabel("Songs scheduled in this Program"))

        table = QTableWidget()
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)

        programs = ProgramService(self.context)
        rows = programs.schedule_for_program(program_id)

        table.setRowCount(len(rows))
        song_id_by_row: dict[int, Any] = {}
        for row_idx, row in enumerate(rows):
            song_id_by_row[row_idx] = row["SongID"]
            pos = row["Position"]
            if pos is not None:
                spin = QSpinBox()
                spin.setRange(1, 999)
                spin.setValue(int(pos))
                spin.valueChanged.connect(
                    lambda v, pid=program_id, sid=row["SongID"]:
                    self._set_schedule_position(pid, sid, v)
                )
                table.setCellWidget(row_idx, 0, spin)
            else:
                table.setItem(row_idx, 0, TableItem(""))

            for col_idx, col_name in enumerate(columns):
                if col_idx == 0:
                    continue
                value = row[col_name]
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)

        table.resizeColumnsToContents()
        table.setSortingEnabled(True)
        table.cellDoubleClicked.connect(
            lambda r, c, tw=table: self._navigate_to_record("Songs", "SongID", tw, r)
        )
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(table)

        if (
            self._pending_schedule_reselect is not None
            and self._pending_schedule_reselect[0] == program_id
        ):
            self._restore_schedule_selection(
                table, song_id_by_row, self._pending_schedule_reselect[1]
            )

        btn_layout = QHBoxLayout()
        add_btn = QPushButton("Add Song")
        del_btn = QPushButton("Remove")
        up_btn = QPushButton("Move Up")
        down_btn = QPushButton("Move Down")

        add_btn.clicked.connect(lambda: self._add_schedule_song(program_id, table))
        del_btn.clicked.connect(lambda: self._delete_schedule_entry(program_id, table))
        up_btn.clicked.connect(
            lambda: self._move_selected_schedule_rows(program_id, table, -1)
        )
        down_btn.clicked.connect(
            lambda: self._move_selected_schedule_rows(program_id, table, 1)
        )
        btn_layout.addWidget(add_btn)
        btn_layout.addWidget(del_btn)
        btn_layout.addWidget(up_btn)
        btn_layout.addWidget(down_btn)
        layout.addLayout(btn_layout)

        return widget

    def _add_schedule_song(self, program_id: Any, table_widget: QTableWidget) -> None:
        programs = ProgramService(self.context)
        existing = programs.schedule_for_program(program_id)
        next_pos = (max(int(entry["Position"]) for entry in existing) + 1) if existing else 1

        songs_repo = repository_for(self.context, "Songs")
        rows = songs_repo.all(order_by="SongID")

        dialog = QDialog(self)
        dialog.setWindowTitle("Add Song to Schedule")
        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.addWidget(QLabel("Choose a song:"))

        list_widget = QListWidget()
        item_ids: list[int] = []
        for row in rows:
            item_ids.append(int(row["SongID"]))
            list_widget.addItem(f"{row['SongID']} - {row['Title']} ({row['Year'] or ''})")
        dlg_layout.addWidget(list_widget)

        pos_spin = QSpinBox()
        pos_spin.setRange(1, 999)
        pos_spin.setValue(next_pos)
        pos_layout = QHBoxLayout()
        pos_layout.addWidget(QLabel("Position:"))
        pos_layout.addWidget(pos_spin)
        dlg_layout.addLayout(pos_layout)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        dlg_layout.addWidget(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        current_index = list_widget.currentRow()
        if current_index < 0:
            return

        song_id = item_ids[current_index]

        try:
            programs.add_song(program_id, float(pos_spin.value()), song_id=song_id)
        except (ProgramValidationError, RecordNotFoundError) as exc:
            QMessageBox.warning(self, "Cannot add", str(exc))
            return

        self.load_table_data(self.current_table)

    def _delete_schedule_entry(self, program_id: Any, table_widget: QTableWidget) -> None:
        selected_rows = table_widget.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(self, "Remove", "Select a row first.")
            return

        row_index = selected_rows[0].row()
        pos_widget = table_widget.cellWidget(row_index, 0)
        if not isinstance(pos_widget, QSpinBox):
            return
        position = pos_widget.value()

        programs = ProgramService(self.context)
        programs.remove_song(program_id, float(position))
        self.load_table_data(self.current_table)

    def _build_scheduled_programs_subform(self, song_id: Any) -> QWidget:
        columns = ["Position", "ProgramID", "ProgName", "DateSched", "DateCreate", "Description"]

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(QLabel("Programs that schedule this Song"))

        table = QTableWidget()
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)

        songs = SongService(self.context)
        rows = songs.programs_scheduling_song(song_id)

        table.setRowCount(len(rows))
        for row_idx, row in enumerate(rows):
            for col_idx, col_name in enumerate(columns):
                value = row[col_name]
                if col_name == "Position" and value is not None:
                    value = int(value)
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)

        table.resizeColumnsToContents()
        table.setSortingEnabled(True)
        table.cellDoubleClicked.connect(
            lambda r, c, tw=table: self._navigate_to_record("Programs", "ProgramID", tw, r)
        )
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(table)

        return widget

    def _set_schedule_position(self, program_id: Any, song_id: Any, new_pos: int) -> None:
        # Position is part of Schedule's primary key, so this can't be
        # a plain UPDATE - look up the song's current position fresh
        # (rather than relying on a value captured when the spinbox
        # was built) and let ProgramService.move_song() do the
        # delete-and-reinsert. Looking it up fresh, instead of trusting
        # a closure-captured old position, keeps this correct even if
        # the same spinbox is edited more than once before a reload.
        schedule_repo = repository_for(self.context, "Schedule")
        matches = schedule_repo.find({"ProgramID": program_id, "SongID": song_id})
        if not matches:
            return

        current_position = matches[0]["Position"]
        if current_position == new_pos:
            return

        programs = ProgramService(self.context)
        try:
            programs.move_song(program_id, current_position, float(new_pos))
        except (ProgramValidationError, RecordNotFoundError, DatabaseError) as exc:
            logger.warning("Could not update schedule position: %s", exc)

    def _move_selected_schedule_rows(
        self, program_id: Any, table_widget: QTableWidget, direction: int,
    ) -> None:
        selected_rows = sorted(
            index.row()
            for index in table_widget.selectionModel().selectedRows()
        )
        if not selected_rows:
            QMessageBox.information(self, "Move", "Select one or more rows first.")
            return

        positions: list[float] = []
        song_ids: set[Any] = set()
        for row in selected_rows:
            pos_widget = table_widget.cellWidget(row, 0)
            if not isinstance(pos_widget, QSpinBox):
                continue
            # Read live .value() rather than a value captured at
            # table-build time, so this stays correct even if the
            # user just nudged a spinbox directly beforehand.
            positions.append(float(pos_widget.value()))
            song_id_item = table_widget.item(row, 1)  # "SongID" column
            if song_id_item is not None and song_id_item.text():
                song_ids.add(song_id_item.text())

        if not positions:
            return

        programs = ProgramService(self.context)
        try:
            programs.move_selected(program_id, positions, direction)
        except (ProgramValidationError, RecordNotFoundError, DatabaseError) as exc:
            logger.warning("Could not move schedule rows: %s", exc)
            return

        # Set before reload so _build_schedule_subform() can restore
        # it - not cleared there, since load_table_data() ends up
        # rebuilding this tab more than once per call (via its own
        # row re-selection), and each rebuild must still reapply the
        # same pending selection. Cleared here instead, once the
        # whole reload cycle has settled.
        self._pending_schedule_reselect = (program_id, song_ids)
        self.load_table_data(self.current_table)
        self._pending_schedule_reselect = None

    @staticmethod
    def _restore_schedule_selection(
        table_widget: QTableWidget,
        song_id_by_row: dict[int, Any],
        song_ids_to_select: set[Any],
    ) -> None:
        matching_rows = sorted(
            row
            for row, song_id in song_id_by_row.items()
            if str(song_id) in song_ids_to_select
        )
        if not matching_rows:
            return

        # The selection may itself be non-adjacent again (e.g. two
        # separate blocks that were both moved) - select each
        # contiguous run of matching rows as its own range.
        run_start = matching_rows[0]
        previous = matching_rows[0]
        for row in matching_rows[1:]:
            if row == previous + 1:
                previous = row
                continue
            table_widget.setRangeSelected(
                QTableWidgetSelectionRange(
                    run_start, 0, previous, table_widget.columnCount() - 1
                ),
                True,
            )
            run_start = row
            previous = row
        table_widget.setRangeSelected(
            QTableWidgetSelectionRange(
                run_start, 0, previous, table_widget.columnCount() - 1
            ),
            True,
        )
