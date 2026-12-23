"""The Browse tab: the record list, the form, saving, deleting and undo."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QDate, QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QDateEdit,
    QDoubleSpinBox,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QTableWidget,
    QWidget,
)

from core.database import DatabaseError
from core.relationships import DIRECT, discover_relationships
from core.repository import repository_for
from services.artwork_service import ArtworkError
from services.delete_undo import UndoError
from ui.base import WindowBase
from ui.common import MAIN_TABLES, SOFT_FOREIGN_KEYS


class BrowseMixin(WindowBase):
    """The Browse tab: the record list, the form, saving, deleting and undo."""

    def _build_form_fields(self) -> None:
        # The pane is named after the table it shows: "Artists record details".
        self.form_group.setTitle(f"{self.current_table} record details")

        while self.form_layout.rowCount() > 0:
            self.form_layout.removeRow(0)

        self.form_fields = {}
        self._form_fk_links = {}
        links = self._direct_cell_links()
        for column_name in self.column_names:
            column_type = self.column_types.get(column_name, "")
            normalized = column_type.lower()
            if "date" in normalized or "datetime" in normalized:
                field = QDateEdit()
                field.setCalendarPopup(True)
            elif "int" in normalized:
                field = QSpinBox()
                field.setMinimum(-10_000_000)
                field.setMaximum(10_000_000)
            elif "real" in normalized or "float" in normalized or "double" in normalized or "numeric" in normalized:
                field = QDoubleSpinBox()
                field.setDecimals(2)
                field.setMinimum(-10_000_000)
                field.setMaximum(10_000_000)
            else:
                field = QLineEdit()

            target_table = links.get(column_name)
            if target_table:
                self._register_fk_field(field, column_name, target_table)

            self.form_fields[column_name] = field
            self.form_layout.addRow(self._field_label(column_name), field)

    def _register_fk_field(self, field: QWidget, column_name: str, target_table: str) -> None:
        """
        Wire a form field up so double-clicking it navigates to the
        linked record, mirroring the main table's cell double-click.
        """
        widgets: list[QWidget] = [field]

        # QSpinBox / QDoubleSpinBox render their text in an internal
        # QLineEdit, which receives mouse events directly - so the
        # filter must be installed there too, not just on the field.
        if isinstance(field, QAbstractSpinBox):
            line_edit = field.lineEdit()
            if line_edit is not None:
                widgets.append(line_edit)

        for widget in widgets:
            widget.installEventFilter(self)
            self._form_fk_links[widget] = (column_name, target_table)

        field.setToolTip(f"Double-click to open the linked {target_table} record")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            isinstance(watched, QWidget)
            and event.type() == QEvent.Type.MouseButtonDblClick
            and watched in self._form_fk_links
        ):
            column_name, target_table = self._form_fk_links[watched]
            self._on_form_field_double_clicked(column_name, target_table)
            return True
        return super().eventFilter(watched, event)

    def _on_form_field_double_clicked(self, column_name: str, target_table: str) -> None:
        if self.current_row is None:
            return

        value = self.current_row.get(column_name)
        if value is None or value == "":
            return

        try:
            numeric_value = int(value)
        except (TypeError, ValueError):
            numeric_value = None

        if numeric_value == 0:
            return

        self._navigate_to_related_value(target_table, column_name, str(value))

    def _field_label(self, column_name: str) -> str:
        label = ""
        for i, ch in enumerate(column_name):
            if i > 0 and ch.isupper() and column_name[i - 1].islower():
                label += " " + ch
            else:
                label += ch
        return label

    @staticmethod
    def _find_column_index(table: QTableWidget, column_name: str) -> int:
        for col in range(table.columnCount()):
            header = table.horizontalHeaderItem(col)
            if header is not None and header.text() == column_name:
                return col
        return -1

    def _on_main_table_double_clicked(self, row: int, column: int) -> None:
        links = self._direct_cell_links()
        if not links or column >= len(self.column_names):
            return

        column_name = self.column_names[column]
        target_table = links.get(column_name)
        if not target_table:
            return

        item = self.table_widget.item(row, column)
        if item is None or not item.text():
            return

        try:
            fk_value = int(item.text())
        except ValueError:
            return

        if fk_value == 0:
            return

        self._navigate_to_record(target_table, column_name, self.table_widget, row)

    def _navigate_to_record(self, target_table: str, target_pk: str | None, table: QTableWidget, row: int) -> None:
        if target_pk is None:
            return
        pk_col = self._find_column_index(table, target_pk)
        if pk_col < 0:
            return
        item = table.item(row, pk_col)
        if item is None or not item.text():
            return
        self._navigate_to_related_value(target_table, target_pk, item.text())

    def _navigate_to_related_value(self, target_table: str, target_pk: str, pk_value: str) -> None:
        self.main_tabs.setCurrentIndex(0)  # Browse tab

        idx = self.table_combo.findText(target_table)
        if idx < 0:
            return
        self.table_combo.setCurrentIndex(idx)

        if target_pk not in self.column_names:
            return
        pk_col_idx = self.column_names.index(target_pk)
        for visual_row in range(self.table_widget.rowCount()):
            cell = self.table_widget.item(visual_row, pk_col_idx)
            if cell is not None and cell.text() == pk_value:
                self.table_widget.selectRow(visual_row)
                self.table_widget.setFocus()
                return

    def _direct_cell_links(self) -> dict[str, str]:
        """
        Return {column_name: target_table} for every "direct" foreign
        key on the current table that points at a table the user can
        actually browse to (MAIN_TABLES) - used to wire up double-
        click navigation on grid cells and form fields.

        Discovered generically via discover_relationships() - no
        column or table names are hardcoded here. A relationship
        pointing at a table outside MAIN_TABLES (e.g.
        Records.Discogs_release -> Discogs) is excluded, since
        _navigate_to_related_value() can only jump to tables in the
        table selector.
        """

        if not self.current_table or not self.context.started:
            return {}

        return {
            relationship.fk_column: relationship.target_table
            for relationship in discover_relationships(
                self.context,
                self.current_table,
                soft_foreign_keys=SOFT_FOREIGN_KEYS,
            )
            if relationship.kind == DIRECT
            and relationship.target_table in MAIN_TABLES
            and relationship.fk_column is not None
        }

    def on_row_selected(self) -> None:
        selected_rows = self.table_widget.selectionModel().selectedRows()
        if not selected_rows:
            return

        visual_row = selected_rows[0].row()
        first_item = self.table_widget.item(visual_row, 0)
        if first_item is None:
            return
        data_index = first_item.data(Qt.ItemDataRole.UserRole)
        if data_index is None or data_index >= len(self.table_rows):
            return

        row = self.table_rows[data_index]
        self.current_row = row
        if self.current_row is not None:
            self._populate_form_from_row(row)
        self._update_related_tabs()

    def _populate_form_from_row(self, row: dict[str, Any]) -> None:
        for column_name, field in self.form_fields.items():
            value = row.get(column_name)
            if isinstance(field, QDateEdit):
                if value is None:
                    field.clear()
                else:
                    if isinstance(value, str):
                        parsed = QDate.fromString(value, "yyyy-MM-dd")
                        if parsed.isValid():
                            field.setDate(parsed)
                    else:
                        field.setDate(value)
            elif isinstance(field, (QSpinBox, QDoubleSpinBox)):
                if value in (None, ""):
                    field.setValue(0)
                else:
                    if isinstance(field, QDoubleSpinBox):
                        field.setValue(float(value))
                    else:
                        field.setValue(int(value))
            elif isinstance(field, QLineEdit):
                field.setText("" if value is None else str(value))

    def start_new_record(self) -> None:
        self.current_row = None
        self.clear_form()
        self.message_label.setText("New row ready. Fill the fields and click Save.")

    def clear_form(self) -> None:
        self.current_row = None
        for field in self.form_fields.values():
            if isinstance(field, QDateEdit):
                field.clear()
            elif isinstance(field, (QSpinBox, QDoubleSpinBox)):
                field.setValue(0)
            elif isinstance(field, QLineEdit):
                field.clear()
        self._update_cover_panel()

    def save_record(self) -> None:
        if not self.current_table:
            return

        try:
            primary_key = self.db.primary_key(self.current_table)
            values = self._collect_form_values()
            repository = repository_for(self.context, self.current_table)

            is_new_row = (
                self.current_row is None
                or primary_key is None
                or self.current_row.get(primary_key) in (None, "")
            )

            field_values = {
                name: values.get(name)
                for name in self.column_names
                if name != primary_key
            }

            if is_new_row:
                repository.insert(field_values, commit=True)
                self.message_label.setText("New row added.")
            else:
                assert primary_key is not None
                assert self.current_row is not None
                repository.update(
                    self.current_row[primary_key],
                    field_values,
                    commit=True,
                )
                self.message_label.setText("Record saved.")

            self.load_table_data(self.current_table)
        except (DatabaseError, ValueError, TypeError) as exc:
            self.message_label.setText(f"Save failed: {exc}")
            QMessageBox.critical(self, "Save failed", str(exc))

    def delete_record(self) -> None:
        if not self.current_table or self.current_row is None:
            return

        primary_key = self.db.primary_key(self.current_table)
        if not primary_key:
            return

        answer = QMessageBox.question(
            self,
            "Delete record",
            f"Delete {self._record_description(self.current_table, primary_key, self.current_row)}?"
            "\n\nYou can bring it back with Undo delete until you delete "
            "something else or close the application.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.message_label.setText("Delete cancelled.")
            return

        try:
            self._deletions.delete(
                self.current_table, self.current_row[primary_key]
            )
            self.message_label.setText(
                "Record deleted. Press Undo delete to bring it back."
            )
            self._update_undo_button()
            self.load_table_data(self.current_table)
        except (DatabaseError, ValueError, TypeError, ArtworkError) as exc:
            self.message_label.setText(f"Delete failed: {exc}")
            QMessageBox.critical(self, "Delete failed", str(exc))

    def _update_undo_button(self) -> None:
        last = self._deletions.last
        self.undo_button.setEnabled(last is not None)

        if last is None:
            self.undo_button.setToolTip("Nothing to undo")
            return

        description = self._record_description(
            last.table, last.primary_key_column, last.row
        )
        self.undo_button.setToolTip(
            f"Bring back {description} (Ctrl+Z while the list has focus)"
        )

    def _undo_delete(self) -> None:
        """Put the most recently deleted record back and show it."""

        try:
            result = self._deletions.restore()
        except (UndoError, DatabaseError) as exc:
            self.message_label.setText(f"Cannot undo: {exc}")
            return

        record = result.record
        self._update_undo_button()

        # Reload first when it is the table already showing:
        # _navigate_to_related_value only reloads if the table changes.
        if record.table == self.current_table:
            self.load_table_data(self.current_table)

        self._navigate_to_related_value(
            record.table, record.primary_key_column, str(record.primary_key_value)
        )

        message = (
            "Restored "
            + self._record_description(
                record.table, record.primary_key_column, record.row
            )
            + "."
        )
        if result.cover_restored is False:
            message += " Its cover could not be restored."
        self.message_label.setText(message)

    @staticmethod
    def _record_description(
        table: str, primary_key: str, row: dict[str, Any]
    ) -> str:
        """e.g. 'Artists #1571 (Roy)': table, id, and the first text value."""

        label = next(
            (
                str(value).strip()
                for column, value in row.items()
                if column != primary_key
                and isinstance(value, str)
                and value.strip()
            ),
            "",
        )
        base = f"{table} #{row[primary_key]}"

        return f"{base} ({label})" if label else base

    def _collect_form_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for column_name, field in self.form_fields.items():
            if isinstance(field, QDateEdit):
                value = field.date().toString("yyyy-MM-dd") if field.date().isValid() else None
                values[column_name] = value
            elif isinstance(field, QSpinBox):
                values[column_name] = field.value()
            elif isinstance(field, QDoubleSpinBox):
                values[column_name] = field.value()
            elif isinstance(field, QLineEdit):
                raw_value = field.text().strip()
                if not raw_value:
                    values[column_name] = None
                    continue

                column_type = self.column_types.get(column_name, "")
                normalized = column_type.lower()
                if "int" in normalized:
                    values[column_name] = int(raw_value)
                elif "real" in normalized or "float" in normalized or "double" in normalized or "numeric" in normalized:
                    values[column_name] = float(raw_value)
                else:
                    values[column_name] = raw_value

        return values

    def filter_rows(self) -> None:
        if not self.current_table:
            return

        search_text = self.search_box.text().strip().lower()
        self.table_widget.clearSelection()

        for row_index in range(self.table_widget.rowCount()):
            row_matches = False
            for column_index in range(self.table_widget.columnCount()):
                item = self.table_widget.item(row_index, column_index)
                if item is not None and search_text in item.text().lower():
                    row_matches = True
                    break
            self.table_widget.setRowHidden(row_index, not row_matches if search_text else False)
