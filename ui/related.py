"""The tabs under the record form: related records and junction tables."""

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
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.database import QueryError
from core.relationship_operations import (
    RelationshipError,
    link,
    list_related,
    reorder,
    unlink,
)
from core.relationships import JUNCTION, Relationship, discover_relationships
from core.repository import RecordNotFoundError, repository_for
from ui.base import WindowBase
from ui.common import SOFT_FOREIGN_KEYS, TableItem, _position_sort_key

logger = logging.getLogger(__name__)


class RelatedMixin(WindowBase):
    """The tabs under the record form: related records and junction tables."""

    def _clear_related_tabs(self) -> None:
        while self.related_tabs.count() > 0:
            self.related_tabs.removeTab(0)

    def _related_relationships(self) -> list[tuple[str, str]]:
        """
        Return (tab_title, relation_marker) pairs for the current
        table.

        Real junction relationships (Sing, Contain, Belong) are
        discovered generically from the schema via
        discover_relationships() - no table names are hardcoded
        for those. Schedule and the "which programs scheduled
        this song" lookup are not junction tables under that
        model (Schedule's own SongID reference is a soft FK, and
        the Song -> Program lookup is two hops away through
        Schedule), so they keep their existing special-cased
        widgets, built by _build_schedule_subform() and
        _build_scheduled_programs_subform().
        """

        if not self.current_table or not self.context.started:
            return []

        relationships: list[tuple[str, str]] = [
            (relationship.target_table, relationship.junction_table)
            for relationship in discover_relationships(
                self.context,
                self.current_table,
                soft_foreign_keys=SOFT_FOREIGN_KEYS,
            )
            if relationship.kind == JUNCTION
            and relationship.junction_table is not None
        ]

        if self.current_table == "Songs":
            relationships.append(
                ("Programs scheduling this Song", "ScheduledPrograms")
            )

        if self.current_table == "Programs":
            relationships.append(("Schedule", "Schedule"))

        return relationships

    def _update_related_tabs(self) -> None:
        self._update_cover_panel()

        for i in range(self.related_tabs.count()):
            title = self.related_tabs.tabText(i)
            widget = self.related_tabs.widget(i)
            table = widget.findChild(QTableWidget) if widget is not None else None
            if table is not None:
                col = table.horizontalHeader().sortIndicatorSection()
                order = table.horizontalHeader().sortIndicatorOrder()
                if col >= 0:
                    key = f"{self._previous_table}:{title}"
                    self._subform_sort_state[key] = (col, order)

        previous_index = self.related_tabs.currentIndex()
        self._clear_related_tabs()

        if not self.current_row or not self.current_table:
            return

        primary_key = self.db.primary_key(self.current_table)
        if not primary_key:
            return

        junction_relationships = {
            relationship.junction_table: relationship
            for relationship in discover_relationships(
                self.context,
                self.current_table,
                soft_foreign_keys=SOFT_FOREIGN_KEYS,
            )
            if relationship.kind == JUNCTION
        }

        for title, relation_table in self._related_relationships():
            if relation_table == "Schedule":
                child_widget = self._build_schedule_subform(
                    self.current_row[primary_key],
                )
                self.related_tabs.addTab(child_widget, title)
                continue

            if relation_table == "ScheduledPrograms":
                child_widget = self._build_scheduled_programs_subform(
                    self.current_row[primary_key],
                )
                self.related_tabs.addTab(child_widget, title)
                continue

            relationship = junction_relationships.get(relation_table)
            if relationship is None:
                continue

            child_widget = self._build_junction_subform(
                relationship,
                title,
                self.current_row[primary_key],
            )
            self.related_tabs.addTab(child_widget, title)

        for i in range(self.related_tabs.count()):
            title = self.related_tabs.tabText(i)
            key = f"{self.current_table}:{title}"
            widget = self.related_tabs.widget(i)
            table = widget.findChild(QTableWidget) if widget is not None else None
            if table is not None:
                if key in self._subform_sort_state:
                    col, order = self._subform_sort_state[key]
                    if 0 <= col < table.columnCount():
                        table.sortItems(col, order)
                table.horizontalHeader().sortIndicatorChanged.connect(
                    lambda col, order, k=key: self._subform_sort_state.update({k: (col, order)})
                )

        if 0 <= previous_index < self.related_tabs.count():
            self.related_tabs.setCurrentIndex(previous_index)

    def _build_junction_subform(
        self,
        relationship: Relationship,
        title: str,
        primary_value: Any,
    ) -> QWidget:
        target_table = relationship.target_table
        target_pk = self.db.primary_key(target_table)

        if target_pk is None:
            widget = QWidget()
            QVBoxLayout(widget).addWidget(
                QLabel(f"Cannot display {title}: {target_table} has no primary key.")
            )
            return widget

        target_columns = [c["name"] for c in self.db.columns(target_table)]
        junction_extra_cols = list(relationship.extra_columns)
        # Only a genuinely numeric extra column (confirmed from the
        # schema, not just named "Position") gets swap/renumber
        # controls. A text column like Contain.Position (vinyl-side
        # labels such as "A1") is free text a user edits directly -
        # numeric reordering buttons would be meaningless for it.
        has_position = "Position" in relationship.numeric_extra_columns

        display_columns = junction_extra_cols + target_columns

        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.addWidget(
            QLabel(f"{title} linked through {relationship.junction_table}")
        )

        table = QTableWidget()
        table.setColumnCount(len(display_columns))
        table.setHorizontalHeaderLabels(display_columns)

        related_rows = list_related(self.context, relationship, primary_value)

        if has_position:
            related_rows.sort(
                key=lambda row: _position_sort_key(row.get("Position"))
            )

        table.setRowCount(len(related_rows))
        table.blockSignals(True)
        for row_idx, row in enumerate(related_rows):
            other_value = row.get(target_pk)
            for col_idx, col_name in enumerate(display_columns):
                value = row.get(col_name)
                is_numeric_extra = col_name in relationship.numeric_extra_columns
                if is_numeric_extra and value is not None:
                    try:
                        pos_int = int(value)
                    except (ValueError, TypeError):
                        pos_int = None
                    if pos_int is not None:
                        spin = QSpinBox()
                        spin.setRange(1, 99)
                        spin.setValue(pos_int)
                        spin.valueChanged.connect(
                            lambda v, ov=other_value, rel=relationship, pv=primary_value, cn=col_name:
                            self._set_junction_field(rel, pv, ov, cn, v)
                        )
                        table.setCellWidget(row_idx, col_idx, spin)
                        continue
                item = TableItem("" if value is None else str(value))
                if col_name in junction_extra_cols:
                    # A free-text extra column (e.g. Contain.Position)
                    # is directly editable - saved on edit below.
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                else:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)
        table.blockSignals(False)

        table.itemChanged.connect(
            lambda item, rel=relationship, pv=primary_value, dc=display_columns, tpk=target_pk:
            self._on_junction_extra_cell_edited(rel, pv, dc, tpk, table, item)
        )

        table.resizeColumnsToContents()
        table.setSortingEnabled(True)
        table.cellDoubleClicked.connect(
            lambda r, c, t=target_table, p=target_pk, tw=table: self._navigate_to_record(t, p, tw, r)
        )
        layout.addWidget(table)

        btn_layout = QHBoxLayout()
        add_btn = QPushButton("Add")
        del_btn = QPushButton("Remove")

        add_btn.clicked.connect(
            lambda: self._add_junction_relation(relationship, primary_value, has_position, table)
        )
        del_btn.clicked.connect(
            lambda: self._delete_junction_relation(relationship, primary_value, display_columns, table)
        )
        btn_layout.addWidget(add_btn)
        btn_layout.addWidget(del_btn)

        if has_position:
            up_btn = QPushButton("Move Up")
            down_btn = QPushButton("Move Down")
            renumber_btn = QPushButton("Renumber")
            up_btn.clicked.connect(
                lambda: self._swap_junction_position(relationship, primary_value, table, -1)
            )
            down_btn.clicked.connect(
                lambda: self._swap_junction_position(relationship, primary_value, table, 1)
            )
            renumber_btn.clicked.connect(
                lambda: self._renumber_junction_positions(relationship, primary_value, table)
            )
            btn_layout.addWidget(up_btn)
            btn_layout.addWidget(down_btn)
            btn_layout.addWidget(renumber_btn)

        layout.addLayout(btn_layout)
        return widget

    def _on_junction_extra_cell_edited(
        self,
        relationship: Relationship,
        primary_value: Any,
        display_columns: list[str],
        target_pk: str,
        table_widget: QTableWidget,
        item: QTableWidgetItem,
    ) -> None:
        col_name = display_columns[item.column()]

        if (
            col_name not in relationship.extra_columns
            or col_name in relationship.numeric_extra_columns
        ):
            return  # Not a free-text extra column - nothing to save.

        pk_col_idx = display_columns.index(target_pk)
        pk_item = table_widget.item(item.row(), pk_col_idx)
        if pk_item is None or not pk_item.text():
            return

        try:
            other_value = int(pk_item.text())
        except ValueError:
            other_value = pk_item.text()

        self._set_junction_field(
            relationship, primary_value, other_value, col_name, item.text()
        )

    def _set_junction_field(
        self, relationship: Relationship, primary_value: Any,
        other_value: Any, field: str, new_value: Any,
    ) -> None:
        try:
            reorder(self.context, relationship, primary_value, other_value, field, new_value)
        except (RelationshipError, RecordNotFoundError, QueryError) as exc:
            logger.warning("Could not update %s: %s", field, exc)

    def _add_junction_relation(
        self, relationship: Relationship, primary_value: Any,
        has_position: bool, table_widget: QTableWidget,
    ) -> None:
        target_table = relationship.target_table
        target_pk = self.db.primary_key(target_table)
        if not target_pk:
            QMessageBox.warning(self, "Cannot add", f"No primary key found for {target_table}")
            return

        target_cols = [c["name"] for c in self.db.columns(target_table) if c["name"] != target_pk]

        target_repo = repository_for(self.context, target_table)
        rows = target_repo.all(order_by=target_pk)

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Add {target_table}")
        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.addWidget(QLabel(f"Choose {target_table} to link:"))

        list_widget = QListWidget()
        item_ids: list[int] = []
        for row in rows:
            item_ids.append(int(row[target_pk]))
            label_parts = [str(row[target_pk])]
            for col in target_cols:
                if row[col] is not None:
                    label_parts.append(str(row[col]))
            list_widget.addItem(" - ".join(label_parts))
        dlg_layout.addWidget(list_widget)

        pos_spin = QSpinBox()
        pos_spin.setRange(1, 99)
        pos_spin.setValue(table_widget.rowCount() + 1)
        if has_position:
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

        other_value = item_ids[current_index]
        extra_values = {"Position": pos_spin.value()} if has_position else None

        try:
            link(self.context, relationship, primary_value, other_value, extra_values=extra_values)
        except RelationshipError:
            pass  # Already linked - matches the old INSERT OR IGNORE behaviour.
        except RecordNotFoundError as exc:
            QMessageBox.warning(self, "Cannot add", str(exc))
            return

        self.load_table_data(self.current_table)

    def _delete_junction_relation(
        self, relationship: Relationship, primary_value: Any,
        display_columns: list[str], table_widget: QTableWidget,
    ) -> None:
        selected_rows = table_widget.selectionModel().selectedRows()
        if not selected_rows:
            QMessageBox.information(self, "Remove", "Select a row first.")
            return

        row_index = selected_rows[0].row()
        target_pk = self.db.primary_key(relationship.target_table)

        if target_pk in display_columns:
            col_idx = display_columns.index(target_pk)
            item = table_widget.item(row_index, col_idx)
            if item is None or not item.text():
                return
            other_value = int(item.text())
        else:
            QMessageBox.warning(self, "Cannot remove", "Cannot identify the related record.")
            return

        unlink(self.context, relationship, primary_value, other_value)
        self.load_table_data(self.current_table)

    def _swap_junction_position(
        self, relationship: Relationship, primary_value: Any,
        table_widget: QTableWidget, direction: int,
    ) -> None:
        prev_sort_col = table_widget.horizontalHeader().sortIndicatorSection()
        prev_sort_order = table_widget.horizontalHeader().sortIndicatorOrder()
        table_widget.setSortingEnabled(False)

        def _restore_sorting() -> None:
            table_widget.setSortingEnabled(True)
            if 0 <= prev_sort_col < table_widget.columnCount():
                table_widget.sortItems(prev_sort_col, prev_sort_order)

        selected_rows = table_widget.selectionModel().selectedRows()
        if not selected_rows:
            _restore_sorting()
            return
        row = selected_rows[0].row()
        target_row = row + direction
        if target_row < 0 or target_row >= table_widget.rowCount():
            _restore_sorting()
            return

        col_headers: list[str] = []
        for i in range(table_widget.columnCount()):
            h = table_widget.horizontalHeaderItem(i)
            col_headers.append(h.text() if h is not None else "")

        target_pk = self.db.primary_key(relationship.target_table)
        pk_col_idx = col_headers.index(target_pk) if target_pk in col_headers else -1
        if pk_col_idx < 0:
            _restore_sorting()
            return

        def _get_other_val(r: int) -> int:
            item = table_widget.item(r, pk_col_idx)
            if item is None or not item.text():
                return 0
            return int(item.text())

        val_a = _get_other_val(row)
        val_b = _get_other_val(target_row)
        if not val_a or not val_b:
            _restore_sorting()
            return

        pos_a_widget = table_widget.cellWidget(row, 0)
        pos_b_widget = table_widget.cellWidget(target_row, 0)
        pos_a = pos_a_widget.value() if isinstance(pos_a_widget, QSpinBox) else 0
        pos_b = pos_b_widget.value() if isinstance(pos_b_widget, QSpinBox) else 0

        try:
            reorder(self.context, relationship, primary_value, val_a, "Position", pos_b)
            reorder(self.context, relationship, primary_value, val_b, "Position", pos_a)
        except (RelationshipError, RecordNotFoundError, QueryError) as exc:
            logger.warning("Could not swap positions: %s", exc)

        self.load_table_data(self.current_table)

    def _renumber_junction_positions(
        self, relationship: Relationship, primary_value: Any,
        table_widget: QTableWidget,
    ) -> None:
        table_widget.setSortingEnabled(False)

        col_headers: list[str] = []
        for i in range(table_widget.columnCount()):
            h = table_widget.horizontalHeaderItem(i)
            col_headers.append(h.text() if h is not None else "")

        target_pk = self.db.primary_key(relationship.target_table)
        pk_col_idx = col_headers.index(target_pk) if target_pk in col_headers else -1
        if pk_col_idx < 0:
            table_widget.setSortingEnabled(True)
            return

        for row in range(table_widget.rowCount()):
            item = table_widget.item(row, pk_col_idx)
            if item is None:
                continue
            other_value = int(item.text())
            try:
                reorder(self.context, relationship, primary_value, other_value, "Position", row + 1)
            except (RelationshipError, RecordNotFoundError, QueryError) as exc:
                logger.warning("Could not renumber position: %s", exc)

        self.load_table_data(self.current_table)
