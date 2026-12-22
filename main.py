"""Music Collection Manager: the application window and entry point.

The window's behaviour is in the ui/ package, one mixin per area;
this file holds what belongs to the window as a whole.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, TypedDict

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

import config
from core.backend import create_database_manager
from core.backup import backup_database, todays_backup
from core.context import DatabaseContext
from core.database import BaseDatabaseManager, ConnectionError
from core.logger import initialise_logger
from core.repository import repository_for
from core.settings import Settings
from services.delete_undo import DeleteUndo
from services.search_service import SearchResult
from ui.base import WindowBase
from ui.browse import BrowseMixin
from ui.common import MAIN_TABLES, SOFT_FOREIGN_KEYS, TableItem
from ui.cover import ArtworkLabel, CoverMixin
from ui.dashboard import DashboardMixin
from ui.discogs import DiscogsMixin
from ui.export import ExportMixin
from ui.related import RelatedMixin
from ui.reports import REPORT_DEFINITIONS, ReportDefinition, ReportsMixin
from ui.schedule import ScheduleMixin
from ui.search import SearchMixin
from ui.shortcuts import ShortcutsMixin
from ui.window_state import WindowStateMixin

logger = logging.getLogger(__name__)

# Names other modules and the tests import from here.
__all__ = [
    "DatabaseInfo",
    "MAIN_TABLES",
    "MainWindow",
    "REPORT_DEFINITIONS",
    "ReportDefinition",
    "SOFT_FOREIGN_KEYS",
    "TableItem",
    "collect_database_info",
    "main",
    "run_startup_tasks",
]


class DatabaseInfo(TypedDict):
    connected: bool
    database: str
    tables: list[str]
    message: str


def collect_database_info(db: BaseDatabaseManager) -> DatabaseInfo:
    """Connect to the database and return a small summary for the UI."""

    try:
        db.connect()
        tables = db.tables()
        return {
            "connected": True,
            "database": db.database_path,
            "tables": tables,
            "message": "Database connection established.",
        }
    except ConnectionError as exc:
        logger.exception("Could not connect to the database")
        return {
            "connected": False,
            "database": db.database_path,
            "tables": [],
            "message": str(exc),
        }


class MainWindow(
    BrowseMixin,
    RelatedMixin,
    ScheduleMixin,
    DashboardMixin,
    ReportsMixin,
    SearchMixin,
    DiscogsMixin,
    WindowStateMixin,
    CoverMixin,
    ShortcutsMixin,
    ExportMixin,
    WindowBase,
):
    """The application window.

    Its behaviour is spread over the mixins in ui/, one per area. This class
    builds the window and owns what is shared: loading the tables and
    closing the window."""

    def __init__(self) -> None:
        super().__init__()

        self.db = create_database_manager()
        self.context = DatabaseContext(self.db)
        self._deletions = DeleteUndo(self.context)
        self.settings = Settings()
        # Set by _move_selected_schedule_rows() right before a reload,
        # so _build_schedule_subform() can restore the same selection
        # (at its new positions) once the table is rebuilt - without
        # this, every Move Up/Down click would drop the selection and
        # force the user to re-select before clicking again.
        self._pending_schedule_reselect: tuple[Any, set[Any]] | None = None
        self._last_search_results: list[SearchResult] = []
        self.current_table = ""
        self.current_row: dict[str, Any] | None = None
        self.column_names: list[str] = []
        self.column_types: dict[str, str] = {}
        self.form_fields: dict[str, QWidget] = {}
        self._form_fk_links: dict[QWidget, tuple[str, str]] = {}
        self.table_rows: list[dict[str, Any]] = []
        self._subform_sort_state: dict[str, tuple[int, Qt.SortOrder]] = {}

        self.setWindowTitle(f"{config.APP_NAME} v{config.APP_VERSION}")
        self.resize(config.WINDOW_WIDTH, config.WINDOW_HEIGHT)
        self._restore_window_geometry()

        self.status_label = QLabel("Initializing...")
        self.status_label.setWordWrap(True)

        self.table_combo = QComboBox()
        self.table_combo.currentTextChanged.connect(self.load_table_data)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_database)

        self.new_button = QPushButton("New")
        self.new_button.clicked.connect(self.start_new_record)

        self.save_button = QPushButton("Save")
        self.save_button.clicked.connect(self.save_record)

        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self.delete_record)

        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.clear_form)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search rows")
        self.search_box.textChanged.connect(self.filter_rows)

        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)

        self.table_widget = QTableWidget()
        self.table_widget.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table_widget.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table_widget.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table_widget.itemSelectionChanged.connect(self.on_row_selected)
        self.table_widget.cellDoubleClicked.connect(self._on_main_table_double_clicked)

        self.form_group = QGroupBox("Record details")
        self.form_layout = QFormLayout(self.form_group)
        self.form_group.setMinimumWidth(320)

        self.related_tabs = QTabWidget()
        self.related_tabs.setMinimumWidth(400)

        controls_layout = QHBoxLayout()
        controls_layout.addWidget(QLabel("Table"))
        controls_layout.addWidget(self.table_combo, 1)
        controls_layout.addWidget(QLabel("Search"))
        controls_layout.addWidget(self.search_box, 1)
        controls_layout.addWidget(self.refresh_button)
        controls_layout.addWidget(self.new_button)
        controls_layout.addWidget(self.save_button)
        controls_layout.addWidget(self.delete_button)

        self.undo_button = QPushButton("Undo delete")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self._undo_delete)
        controls_layout.addWidget(self.undo_button)
        controls_layout.addWidget(self.clear_button)

        self.browse_export_button = QPushButton("Export")
        self.browse_export_button.clicked.connect(
            lambda: self._export_table_widget(
                self.table_widget,
                f"{self.current_table or 'export'}.csv",
                self.current_table or "Export",
            )
        )
        controls_layout.addWidget(self.browse_export_button)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.table_widget)

        side_panel = QWidget()
        side_layout = QVBoxLayout(side_panel)
        self.cover_group = QGroupBox("Cover")
        cover_layout = QVBoxLayout(self.cover_group)
        self.cover_label = ArtworkLabel()
        self.cover_label.imageDropped.connect(self._on_cover_dropped)
        cover_layout.addWidget(
            self.cover_label, alignment=Qt.AlignmentFlag.AlignHCenter
        )
        self.cover_choose_button = QPushButton("Choose image...")
        self.cover_choose_button.setToolTip(
            "Pick a picture file, or drag one onto the cover area"
        )
        self.cover_choose_button.clicked.connect(self._choose_cover)
        self.cover_remove_button = QPushButton("Remove image")
        self.cover_remove_button.clicked.connect(self._remove_cover)
        cover_layout.addWidget(self.cover_choose_button)
        cover_layout.addWidget(self.cover_remove_button)
        self.cover_group.setVisible(False)

        # The cover sits beside the record details rather than under
        # them, so the related-record tabs below keep their height.
        details_row = QHBoxLayout()
        details_row.addWidget(self.form_group, 1)
        details_row.addWidget(
            self.cover_group, 0, Qt.AlignmentFlag.AlignTop
        )
        side_layout.addLayout(details_row)

        side_layout.addWidget(self.related_tabs, 1)

        splitter.addWidget(side_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)

        main_layout = QVBoxLayout()
        main_layout.addLayout(controls_layout)
        main_layout.addWidget(self.status_label)
        main_layout.addWidget(self.message_label)
        main_layout.addWidget(splitter, 1)

        container = QWidget(self)
        container.setLayout(main_layout)
        self._browse_widget = container

        self.main_tabs = QTabWidget()
        self.main_tabs.addTab(container, "Browse")
        self.main_tabs.addTab(self._build_dashboard_tab(), "Dashboard")
        self.main_tabs.addTab(self._build_reports_tab(), "Reports")
        self.main_tabs.addTab(self._build_search_tab(), "Search")
        self.main_tabs.addTab(self._build_discogs_tab(), "Discogs")
        self.main_tabs.currentChanged.connect(self._on_main_tab_changed)

        self.setCentralWidget(self.main_tabs)
        self._install_shortcuts()
        self._build_menu()

        self.refresh_database()
        self._restore_last_table()
        self._restore_last_tab()

    def refresh_database(self) -> None:
        info = collect_database_info(self.db)

        if info["connected"]:
            if not self.context.started:
                self.context.start(load_schema=True)
            else:
                self.context.refresh_schema()

        self.status_label.setText(
            f"Connected: {info['connected']}\nDatabase: {info['database']}"
        )
        self.message_label.setText(str(info["message"]))

        self._populate_table_selector(info["tables"])

        if not info["connected"]:
            QMessageBox.critical(self, "Database error", str(info["message"]))
            return

        if self.current_table and self.table_combo.count() > 0 and self.current_table not in [self.table_combo.itemText(index) for index in range(self.table_combo.count())]:
            self.current_table = ""

        if self.current_table:
            self.load_table_data(self.current_table)
        elif self.table_combo.count() > 0:
            self.table_combo.setCurrentIndex(0)
            self.load_table_data()
        else:
            self._clear_related_tabs()

    def _populate_table_selector(self, available_tables: list[str]) -> None:
        selected_table = self.table_combo.currentText()
        visible_tables = [table for table in MAIN_TABLES if table in available_tables]

        self.table_combo.blockSignals(True)
        self.table_combo.clear()
        self.table_combo.addItems(visible_tables)
        if selected_table in visible_tables:
            self.table_combo.setCurrentText(selected_table)
        elif visible_tables:
            self.table_combo.setCurrentIndex(0)
        self.table_combo.blockSignals(False)

    def load_table_data(self, table_name: str | None = None) -> None:
        if not table_name:
            table_name = self.table_combo.currentText()

        if not table_name:
            return

        previous_pk = None
        previous_pk_col = None
        if self.current_row is not None and self.current_table:
            pk = self.db.primary_key(self.current_table)
            if pk and pk in self.current_row:
                previous_pk = str(self.current_row[pk])
                previous_pk_col = pk
        self._previous_table = self.current_table
        self.current_table = table_name
        self.column_names = [column["name"] for column in self.db.columns(table_name)]
        self.column_types = {column["name"]: str(column["type"]) for column in self.db.columns(table_name)}
        self._build_form_fields()

        primary_key = self.db.primary_key(table_name)
        repository = repository_for(self.context, table_name)
        self.table_rows = repository.all(order_by=primary_key)

        self.table_widget.setSortingEnabled(False)
        self.table_widget.setColumnCount(len(self.column_names))
        self.table_widget.setRowCount(len(self.table_rows))
        self.table_widget.setHorizontalHeaderLabels(self.column_names)

        for row_index, row in enumerate(self.table_rows):
            for column_index, column_name in enumerate(self.column_names):
                value = row.get(column_name)
                text = "" if value is None else str(value)
                item = TableItem(text)
                if column_index == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row_index)
                self.table_widget.setItem(row_index, column_index, item)

        self.table_widget.resizeColumnsToContents()
        self.table_widget.setSortingEnabled(True)
        self.table_widget.clearSelection()

        if self.table_rows:
            self.current_row = self.table_rows[0]
            self._populate_form_from_row(self.current_row)
            if previous_pk is not None and previous_pk_col in self.column_names:
                pk_col_idx = self.column_names.index(previous_pk_col)
                for row in range(self.table_widget.rowCount()):
                    item = self.table_widget.item(row, pk_col_idx)
                    if item is not None and item.text() == previous_pk:
                        self.table_widget.selectRow(row)
                        break
                else:
                    self.table_widget.selectRow(0)
            else:
                self.table_widget.selectRow(0)
        else:
            self.current_row = None
            self.clear_form()

        self._update_related_tabs()

    def _on_main_tab_changed(self, index: int) -> None:
        if not self.context.started:
            return

        widget = self.main_tabs.widget(index)

        if widget is self._dashboard_widget:
            self._refresh_dashboard()
        elif widget is self._reports_widget:
            self._run_selected_report()
        elif widget is self._discogs_widget:
            self._refresh_discogs()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._save_window_state()

        if self.db.connected:
            self.db.disconnect()
        super().closeEvent(event)


def run_startup_tasks() -> None:
    """
    Start logging and take the automatic backup (at most one a day).

    Runs before the window (and so the database connection) exists,
    so the backup copies a database nothing has open. A failed
    backup is logged and never stops the application starting.
    """

    initialise_logger()

    # The automatic backup copies the SQLite database file. For any other
    # database that file is not the data in use, so a copy of it would be
    # a misleading "backup": say so instead, and leave the job to the
    # database's own tools.
    if config.DATABASE_BACKEND != "sqlite":
        logger.info(
            "Automatic backup is for the SQLite file only and is skipped "
            "for the %s database; back that up with its own tools "
            "(for PostgreSQL: pg_dump).",
            config.DATABASE_BACKEND,
        )
        return

    # One backup per day is enough: with MAX_BACKUPS of 30 that keeps
    # thirty days of history instead of thirty launches' worth.
    existing = todays_backup() if config.AUTO_BACKUP else None
    if existing is not None:
        logger.info(
            "Today's backup already exists (%s); not taking another.",
            existing.name,
        )
        return

    try:
        backup = backup_database()
    except OSError as exc:
        logger.warning("Automatic backup failed: %s", exc)
        return

    if backup is None:
        logger.info("Automatic backup skipped (disabled or no database yet).")
    else:
        logger.info("Database backed up to %s", backup.name)


def main() -> int:
    run_startup_tasks()

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setApplicationVersion(config.APP_VERSION)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
