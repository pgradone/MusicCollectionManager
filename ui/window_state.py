"""Remembering the window, and the View > Theme menu."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QTableWidget,
)

from theme import THEME_LABELS, ThemeError, apply_theme, current_theme, normalise_theme
from ui.base import WindowBase
from ui.common import MAIN_TABLES


class WindowStateMixin(WindowBase):
    """Remembering the window, and the View > Theme menu."""

    @staticmethod
    def _saved_int(value: Any, low: int, high: int) -> int | None:
        """The value if it is a whole number in range, else None.
        (True and False are not whole numbers here.)"""

        if type(value) is int and low <= value <= high:
            return value

        return None

    @staticmethod
    def _is_reachable(rect: QRect) -> bool:
        """
        Whether a window at `rect` could be seen and grabbed on one of
        the screens now connected. A saved position from a monitor that
        is no longer there must not open the window out of sight.
        """

        for screen in QGuiApplication.screens():
            available = screen.availableGeometry()
            visible = rect.intersected(available)

            if (
                visible.width() >= 100
                and visible.height() >= 100
                and available.top() <= rect.top() <= available.bottom() - 100
            ):
                return True

        return False

    def _restore_window_geometry(self) -> None:
        width = self._saved_int(self.settings.get("window_width"), 600, 10000)
        height = self._saved_int(self.settings.get("window_height"), 400, 10000)

        if width is not None and height is not None:
            self.resize(width, height)

        x = self._saved_int(self.settings.get("window_x"), -10000, 20000)
        y = self._saved_int(self.settings.get("window_y"), -10000, 20000)

        if (
            x is not None
            and y is not None
            and self._is_reachable(QRect(x, y, self.width(), self.height()))
        ):
            self.move(x, y)

        if self.settings.get("maximized") is True:
            self.setWindowState(
                self.windowState() | Qt.WindowState.WindowMaximized
            )

    def _restore_last_table(self) -> None:
        """Show the table that was open last time. Done through the combo
        box itself, so the box and the table shown stay in step."""

        table = self.settings.get("last_table")

        if not isinstance(table, str) or table not in MAIN_TABLES:
            return

        index = self.table_combo.findText(table)

        if index >= 0 and index != self.table_combo.currentIndex():
            self.table_combo.setCurrentIndex(index)

    def _restore_last_tab(self) -> None:
        """Open on the tab that was showing last time."""

        index = self._saved_int(
            self.settings.get("last_tab"), 0, self.main_tabs.count() - 1
        )

        if index is not None and index != self.main_tabs.currentIndex():
            self.main_tabs.setCurrentIndex(index)

    def _save_window_state(self) -> None:
        # The position saved is the FRAME's (title bar and borders
        # included), because that is what move() takes when it is
        # restored. geometry() is the area inside the frame; using it
        # would shift the window by the frame's width at every start.
        if self.isMaximized():
            # A maximised window remembers where and how big it will be
            # when it is restored: normalGeometry() is the inner area, so
            # step back out by the frame's offset.
            normal = self.normalGeometry()
            frame_offset = self.geometry().topLeft() - self.frameGeometry().topLeft()
            position = normal.topLeft() - frame_offset
            size = normal.size()
        else:
            position = self.frameGeometry().topLeft()
            size = self.size()

        self.settings.update(
            {
                "window_width": size.width(),
                "window_height": size.height(),
                "window_x": position.x(),
                "window_y": position.y(),
                "maximized": self.isMaximized(),
                "last_table": self.current_table or None,
                "last_tab": self.main_tabs.currentIndex(),
            }
        )

    def _build_menu(self) -> None:
        theme_menu = self.menuBar().addMenu("&View").addMenu("&Theme")
        group = QActionGroup(self)
        group.setExclusive(True)

        self._theme_actions: dict[str, QAction] = {}

        for name, label in THEME_LABELS.items():
            action = QAction(label, self)
            action.setCheckable(True)
            action.triggered.connect(
                lambda _checked=False, n=name: self._set_theme(n)
            )
            group.addAction(action)
            theme_menu.addAction(action)
            self._theme_actions[name] = action

        help_action = QAction("&Keyboard Shortcuts", self)
        help_action.setShortcut(QKeySequence("F1"))
        help_action.triggered.connect(self._show_shortcut_help)
        self.menuBar().addMenu("&Help").addAction(help_action)

        # At startup: apply what was saved, without rewriting it.
        self._set_theme(self.settings.get("theme"), save=False)

    def _set_theme(self, name: Any, *, save: bool = True) -> None:
        wanted = normalise_theme(name)
        app = QApplication.instance()

        if isinstance(app, QApplication):
            try:
                apply_theme(app, wanted)
            except ThemeError as exc:
                self.message_label.setText(f"Theme not applied: {exc}.")
                # The look is back to the system default. Keep what was
                # saved, so the theme returns once the problem is fixed.
                wanted = current_theme()
                save = False

        self._theme_actions[wanted].setChecked(True)

        # Column widths were measured under the old look; a new look
        # changes the type and spacing, so measure them again.
        for table in self.findChildren(QTableWidget):
            table.resizeColumnsToContents()

        if save:
            self.settings.set("theme", wanted)
