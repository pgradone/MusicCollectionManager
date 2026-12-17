"""Keyboard shortcuts."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import (
    QKeyEvent,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.base import WindowBase

# (what is shown, the keys it stands for, what they do). One list feeds the
# Help window; a test compares `keys` with the shortcuts actually
# registered, so the help cannot drift from the behaviour.
SHORTCUT_HELP: list[tuple[str, tuple[str, ...], str]] = [
    (
        "Ctrl+1 to Ctrl+5",
        ("Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5"),
        "Go to Browse, Dashboard, Reports, Search or Discogs",
    ),
    ("Ctrl+F", ("Ctrl+F",), "Jump to the search or filter box of this tab"),
    ("Esc", ("Esc",), "Clear the search or filter box you are typing in"),
    ("F5", ("F5",), "Reload what this tab shows"),
    ("Ctrl+E", ("Ctrl+E",), "Export the rows shown on this tab"),
    ("Ctrl+N", ("Ctrl+N",), "Start a new record (Browse)"),
    ("Ctrl+S", ("Ctrl+S",), "Save the record being edited (Browse)"),
    (
        "Delete",
        ("Delete",),
        "Delete the selected record, after asking (while the list has focus)",
    ),
    (
        "Ctrl+Z",
        ("Ctrl+Z",),
        "Bring back the record just deleted (while the list has focus)",
    ),
    (
        "Alt+Up / Alt+Down",
        ("Alt+Up", "Alt+Down"),
        "Move the selected Schedule rows up or down",
    ),
    ("F1", ("F1",), "Show this list"),
]


class EscapeClearsText(QObject):
    """
    Event filter for a one-line box: Esc empties it. With nothing in the
    box Esc passes through untouched, so it still cancels a cell edit or
    closes a dialog as usual.
    """

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            isinstance(watched, QLineEdit)
            and isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
            and watched.text()
        ):
            watched.clear()
            return True

        return False


class ShortcutsMixin(WindowBase):
    """Keyboard shortcuts."""

    def _install_shortcuts(self) -> None:
        self._shortcuts: dict[str, QShortcut] = {}

        def add(
            key: str,
            handler: Callable[[], None],
            *,
            widget: QWidget | None = None,
        ) -> None:
            shortcut = QShortcut(QKeySequence(key), widget or self)
            if widget is not None:
                # Only while that widget has focus - a window-wide
                # Delete would fire while erasing text in a box.
                shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(handler)
            self._shortcuts[key] = shortcut

        for index in range(self.main_tabs.count()):
            key = f"Ctrl+{index + 1}"
            add(key, lambda i=index: self.main_tabs.setCurrentIndex(i))
            self.main_tabs.setTabToolTip(index, key)

        add("Ctrl+F", self._shortcut_find)
        add("F5", self._shortcut_refresh)
        add("Ctrl+E", self._shortcut_export)
        add("Ctrl+N", self._shortcut_new)
        add("Ctrl+S", self._shortcut_save)
        add("Alt+Up", lambda: self._shortcut_move_schedule("Move Up"))
        add("Alt+Down", lambda: self._shortcut_move_schedule("Move Down"))
        add("Delete", self._shortcut_delete, widget=self.table_widget)
        add("Ctrl+Z", self._shortcut_undo, widget=self.table_widget)

        # Esc empties the three search / lookup boxes while they have focus.
        self._escape_filters = []
        for box in (
            self.search_box,
            self._global_search_box,
            self._discogs_id_box,
        ):
            escape = EscapeClearsText(box)
            box.installEventFilter(escape)
            self._escape_filters.append(escape)

        self._shortcut_help_dialog = None

        self.refresh_button.setToolTip("Reload the data (F5)")
        self.new_button.setToolTip("Start a new record (Ctrl+N)")
        self.save_button.setToolTip("Save the record (Ctrl+S)")
        self.browse_export_button.setToolTip("Export the rows shown (Ctrl+E)")
        self.search_box.setToolTip("Filter the rows shown (Ctrl+F; Esc clears)")
        self.delete_button.setToolTip(
            "Delete the selected record - asks first "
            "(Delete key while the list has focus)"
        )
        self.undo_button.setToolTip("Nothing to undo")

    def _on_browse_tab(self) -> bool:
        return self.main_tabs.currentWidget() is self._browse_widget

    def _shortcut_find(self) -> None:
        """Ctrl+F: jump to the current tab's search / lookup box."""

        current = self.main_tabs.currentWidget()

        if current is self._browse_widget:
            box = self.search_box
        elif current is self._search_widget:
            box = self._global_search_box
        elif current is self._discogs_widget:
            box = self._discogs_id_box
        else:
            return

        box.setFocus()
        box.selectAll()

    def _shortcut_refresh(self) -> None:
        """F5: reload whatever the current tab shows."""

        current = self.main_tabs.currentWidget()

        if current is self._browse_widget:
            self.refresh_database()
        elif current is self._dashboard_widget:
            self._refresh_dashboard()
        elif current is self._reports_widget:
            self._run_selected_report()
        elif current is self._search_widget:
            self._run_global_search()
        elif current is self._discogs_widget:
            self._refresh_discogs()

    def _shortcut_export(self) -> None:
        """Ctrl+E: press the current tab's Export button (Dashboard has none)."""

        current = self.main_tabs.currentWidget()

        if current is self._browse_widget:
            self.browse_export_button.click()
        elif current is self._reports_widget:
            self._reports_export_button.click()
        elif current is self._search_widget:
            self._search_export_button.click()
        elif current is self._discogs_widget:
            self._discogs_export_button.click()

    def _shortcut_new(self) -> None:
        """Ctrl+N: start a new record (Browse tab only)."""

        if self._on_browse_tab():
            self.new_button.click()

    def _shortcut_save(self) -> None:
        """Ctrl+S: save the record being edited (Browse tab only)."""

        if self._on_browse_tab():
            self.save_button.click()

    def _shortcut_delete(self) -> None:
        """Delete key (record list focused): press Delete, which asks first."""

        self.delete_button.click()

    def _shortcut_undo(self) -> None:
        """Ctrl+Z (record list focused): press Undo delete."""

        self.undo_button.click()

    def _shortcut_move_schedule(self, button_text: str) -> None:
        """
        Alt+Up / Alt+Down: press Move Up / Move Down in the related
        tab that is showing (the Schedule of a Program). Does nothing
        when that tab has no such button.
        """

        if not self._on_browse_tab():
            return

        tab = self.related_tabs.currentWidget()

        if tab is None:
            return

        for button in tab.findChildren(QPushButton):
            if button.text() == button_text:
                button.click()
                return

    def _show_shortcut_help(self) -> None:
        """Help > Keyboard Shortcuts (F1): a small window listing the keys."""

        dialog = self._shortcut_help_dialog

        if dialog is None:
            dialog = QDialog(self)
            dialog.setWindowTitle("Keyboard Shortcuts")
            layout = QVBoxLayout(dialog)

            table = QTableWidget(len(SHORTCUT_HELP), 2)
            table.setHorizontalHeaderLabels(["Keys", "What it does"])
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            # Size the list to its rows: row height depends on the look in
            # use, and a fixed height hid the last rows in the dark theme.
            table.setSizeAdjustPolicy(
                QAbstractScrollArea.SizeAdjustPolicy.AdjustToContents
            )

            for row, (label, _keys, description) in enumerate(SHORTCUT_HELP):
                table.setItem(row, 0, QTableWidgetItem(label))
                table.setItem(row, 1, QTableWidgetItem(description))

            table.resizeColumnsToContents()
            table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(table)

            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.close)
            layout.addWidget(buttons)

            dialog.setMinimumWidth(680)
            self._shortcut_help_dialog = dialog

        dialog.adjustSize()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
