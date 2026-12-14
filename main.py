from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from PySide6.QtCore import QDate, QEvent, QMimeData, QObject, QRect, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QKeySequence,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTableWidgetSelectionRange,
    QVBoxLayout,
    QWidget,
)

import config
from core.backup import backup_database, todays_backup
from core.context import DatabaseContext
from core.database import ConnectionError, DatabaseError, DatabaseManager, QueryError
from core.export import export_to_csv, export_to_excel, export_to_pdf
from core.logger import initialise_logger
from core.settings import Settings
from core.relationship_operations import RelationshipError, link, list_related, reorder, unlink
from core.relationships import DIRECT, JUNCTION, Relationship, SoftForeignKey, discover_relationships
from core.repository import RecordNotFoundError, repository_for
from services.artwork_service import ArtworkError, ArtworkService
from services.delete_undo import DeleteUndo, UndoError
from services.discogs_import import DiscogsImporter, DiscogsImportError
from services.discogs_service import DiscogsService
from services.program_service import ProgramService, ProgramValidationError
from services.report_service import ReportService
from services.search_service import SearchResult, SearchService
from services.song_service import SongService
from theme import THEME_LABELS, ThemeError, apply_theme, current_theme, normalise_theme


logger = logging.getLogger(__name__)

MAIN_TABLES = ["Artists", "Songs", "Records", "Programs", "Styles"]

# Columns that function as foreign keys in the real data but were never
# declared with a FOREIGN KEY constraint in the schema (confirmed by
# inspecting the actual table DDL). Supplied to discover_relationships()
# so the generic relationship engine can still find them.
SOFT_FOREIGN_KEYS = [
    SoftForeignKey(
        table="Records",
        column="ArtistID",
        referenced_table="Artists",
        referenced_column="ArtistID",
    ),
    SoftForeignKey(
        table="Schedule",
        column="SongID",
        referenced_table="Songs",
        referenced_column="SongID",
    ),
]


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


class DatabaseInfo(TypedDict):
    connected: bool
    database: str
    tables: list[str]
    message: str


class TableItem(QTableWidgetItem):
    def __lt__(self, other):
        if isinstance(other, QTableWidgetItem):
            try:
                return float(self.text()) < float(other.text())
            except (ValueError, TypeError):
                pass
        return self.text() < other.text()


def collect_database_info(db: DatabaseManager) -> DatabaseInfo:
    """Connect to the database and return a small summary for the UI."""

    try:
        db.connect()
        tables = db.tables()
        return {
            "connected": True,
            "database": str(db.database),
            "tables": tables,
            "message": "Database connection established.",
        }
    except ConnectionError as exc:
        logger.exception("Could not connect to the database")
        return {
            "connected": False,
            "database": str(db.database),
            "tables": [],
            "message": str(exc),
        }


def _position_sort_key(value: Any) -> tuple[int, str]:
    """
    Sort key mirroring SQLite's old ORDER BY CAST(Position AS INTEGER),
    Position: numeric-leading values sort by that number first, with
    the raw text as a tiebreak; anything else (including the vinyl-
    side labels like "A1" that Contain actually stores) sorts as 0,
    then by its own text.
    """

    if value is None:
        return (0, "")

    text = str(value)
    match = re.match(r"^\s*[-+]?\d+", text)
    numeric = int(match.group()) if match else 0

    return (numeric, text)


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


# Column headers and the dict keys they show, for the Discogs tab's
# release list (DiscogsService.list_releases adds "RecordTitle").
_DISCOGS_COLUMNS: list[tuple[str, str]] = [
    ("Release ID", "release_id"),
    ("Artist", "Artist"),
    ("Title", "Title"),
    ("Label", "Label"),
    ("Format", "Format"),
    ("Record", "RecordTitle"),
]


class ArtworkLabel(QLabel):
    """
    The picture area of the Cover panel. Besides showing the image it
    accepts an image file dragged onto it from the file explorer and
    reports its path through imageDropped; what to do with the file
    is up to the window.
    """

    imageDropped = Signal(str)

    SIDE = 200

    def __init__(self) -> None:
        super().__init__("No cover")
        self.setFixedSize(self.SIDE, self.SIDE)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setAcceptDrops(True)

    @staticmethod
    def _dropped_file(mime: QMimeData) -> str | None:
        if not mime.hasUrls():
            return None

        for url in mime.urls():
            if url.isLocalFile():
                return url.toLocalFile()

        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dropped_file(event.mimeData()) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        path = self._dropped_file(event.mimeData())

        if path is None:
            event.ignore()
            return

        event.acceptProposedAction()
        self.imageDropped.emit(path)


class MainWindow(QMainWindow):
    """Starter CRUD dashboard for the main database tables."""

    def __init__(self) -> None:
        super().__init__()

        self.db = DatabaseManager()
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

    def _build_form_fields(self) -> None:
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

    def _clear_related_tabs(self) -> None:
        while self.related_tabs.count() > 0:
            self.related_tabs.removeTab(0)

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

    # ========================================================
    # Dashboard tab
    # ========================================================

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

    # ========================================================
    # Reports tab
    # ========================================================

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

    # ========================================================
    # Search tab
    # ========================================================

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

    # ========================================================
    # Discogs tab
    # ========================================================

    def _build_discogs_tab(self) -> QWidget:
        widget = QWidget()
        self._discogs_widget = widget
        self._discogs_releases: dict[str, dict[str, Any]] = {}
        layout = QVBoxLayout(widget)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Discogs ID or link:"))
        self._discogs_id_box = QLineEdit()
        self._discogs_id_box.setPlaceholderText(
            "e.g. 98675, [r98675] or a discogs.com release link"
        )
        self._discogs_id_box.returnPressed.connect(self._run_discogs_lookup)
        controls.addWidget(self._discogs_id_box, 1)

        lookup_btn = QPushButton("Look up")
        lookup_btn.clicked.connect(self._run_discogs_lookup)
        controls.addWidget(lookup_btn)

        self._discogs_filter = QComboBox()
        self._discogs_filter.addItem("All releases", None)
        self._discogs_filter.addItem("Linked to a record", True)
        self._discogs_filter.addItem("Not linked yet", False)
        self._discogs_filter.currentIndexChanged.connect(self._refresh_discogs)
        controls.addWidget(self._discogs_filter)

        import_btn = QPushButton("Import export...")
        import_btn.clicked.connect(self._import_discogs_export)
        controls.addWidget(import_btn)

        self._discogs_export_button = QPushButton("Export")
        self._discogs_export_button.clicked.connect(
            lambda: self._export_table_widget(
                self._discogs_table, "discogs_releases.csv", "Discogs Releases"
            )
        )
        controls.addWidget(self._discogs_export_button)
        layout.addLayout(controls)

        self._discogs_status = QLabel("")
        layout.addWidget(self._discogs_status)

        splitter = QSplitter(Qt.Orientation.Vertical)

        self._discogs_table = QTableWidget()
        self._discogs_table.setColumnCount(len(_DISCOGS_COLUMNS))
        self._discogs_table.setHorizontalHeaderLabels(
            [label for label, _key in _DISCOGS_COLUMNS]
        )
        self._discogs_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._discogs_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._discogs_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self._discogs_table.setSortingEnabled(True)
        self._discogs_table.itemSelectionChanged.connect(
            self._on_discogs_release_selected
        )
        self._discogs_table.cellDoubleClicked.connect(
            self._on_discogs_release_double_clicked
        )
        splitter.addWidget(self._discogs_table)

        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        self._discogs_detail_label = QLabel("Select a release.")
        self._discogs_detail_label.setWordWrap(True)
        detail_layout.addWidget(self._discogs_detail_label)

        self._discogs_tracks_group = QGroupBox("Songs on the linked record")
        tracks_layout = QVBoxLayout(self._discogs_tracks_group)
        self._discogs_tracks_table = QTableWidget()
        self._discogs_tracks_table.setColumnCount(3)
        self._discogs_tracks_table.setHorizontalHeaderLabels(
            ["Position", "SongID", "Title"]
        )
        self._discogs_tracks_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self._discogs_tracks_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._discogs_tracks_table.cellDoubleClicked.connect(
            lambda r, c: self._navigate_to_record(
                "Songs", "SongID", self._discogs_tracks_table, r
            )
        )
        tracks_layout.addWidget(self._discogs_tracks_table)
        detail_layout.addWidget(self._discogs_tracks_group)

        self._discogs_suggest_group = QGroupBox("Suggested records for this release")
        suggest_layout = QVBoxLayout(self._discogs_suggest_group)
        self._discogs_suggest_table = QTableWidget()
        self._discogs_suggest_table.setColumnCount(4)
        self._discogs_suggest_table.setHorizontalHeaderLabels(
            ["Match", "RecordID", "Title", "Artist"]
        )
        self._discogs_suggest_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self._discogs_suggest_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._discogs_suggest_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self._discogs_suggest_table.cellDoubleClicked.connect(
            lambda r, c: self._navigate_to_record(
                "Records", "RecordID", self._discogs_suggest_table, r
            )
        )
        suggest_layout.addWidget(self._discogs_suggest_table)
        self._discogs_link_button = QPushButton("Link selected record")
        self._discogs_link_button.clicked.connect(
            self._link_selected_discogs_suggestion
        )
        suggest_layout.addWidget(self._discogs_link_button)
        detail_layout.addWidget(self._discogs_suggest_group)

        self._discogs_tracks_group.setVisible(False)
        self._discogs_suggest_group.setVisible(False)

        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        return widget

    def _selected_discogs_release_id(self) -> str | None:
        rows = self._discogs_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self._discogs_table.item(rows[0].row(), 0)
        return item.text() if item is not None else None

    def _select_discogs_release(self, release_id: str) -> bool:
        for row in range(self._discogs_table.rowCount()):
            item = self._discogs_table.item(row, 0)
            if item is not None and item.text() == release_id:
                self._discogs_table.selectRow(row)
                self._discogs_table.scrollToItem(item)
                return True
        return False

    def _refresh_discogs(self) -> None:
        if not self.context.started:
            return

        previously_selected = self._selected_discogs_release_id()
        releases = DiscogsService(self.context).list_releases(
            linked=self._discogs_filter.currentData()
        )
        self._discogs_releases = {r["release_id"]: r for r in releases}

        table = self._discogs_table
        table.setSortingEnabled(False)
        table.clearSelection()
        table.setRowCount(len(releases))
        for row_idx, release in enumerate(releases):
            for col_idx, (_label, key) in enumerate(_DISCOGS_COLUMNS):
                value = release.get(key)
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)
        table.resizeColumnsToContents()
        table.setSortingEnabled(True)

        self._discogs_status.setText(f"{len(releases)} release(s)")

        if previously_selected is None or not self._select_discogs_release(
            previously_selected
        ):
            self._on_discogs_release_selected()

    def _on_discogs_release_selected(self) -> None:
        self._discogs_tracks_group.setVisible(False)
        self._discogs_suggest_group.setVisible(False)

        release_id = self._selected_discogs_release_id()
        if release_id is None:
            self._discogs_detail_label.setText("Select a release.")
            return

        service = DiscogsService(self.context)
        lookup = service.lookup(release_id)
        if lookup is None:
            self._discogs_detail_label.setText("Release not found.")
            return

        release = lookup.release
        lines = [
            f"{release['Artist'] or ''} - {release['Title'] or ''}"
            f"   [{release['Label'] or ''}, {release['Format'] or ''}]"
            f"   Released: {release['Released'] or '?'}"
            f"   Discogs ID {release_id}"
        ]

        if lookup.record is not None:
            record = lookup.record
            artist = lookup.artist
            artist_name = (
                f"{artist['Name'] or ''} {artist['Surname'] or ''}".strip()
                if artist is not None
                else "no artist"
            )
            lines.append(
                f"Linked to record #{record['RecordID']}: "
                f"{record['Title'] or ''} ({artist_name})"
            )
            self._fill_discogs_tracks(lookup.tracks)
            self._discogs_tracks_group.setVisible(True)
        else:
            lines.append("Not linked to a record yet.")
            self._fill_discogs_suggestions(service, release_id)
            self._discogs_suggest_group.setVisible(True)

        self._discogs_detail_label.setText("\n".join(lines))

    def _fill_discogs_tracks(self, tracks: list[dict[str, Any]]) -> None:
        table = self._discogs_tracks_table
        table.setRowCount(len(tracks))
        for row_idx, track in enumerate(tracks):
            for col_idx, key in enumerate(["Position", "SongID", "Title"]):
                value = track.get(key)
                item = TableItem("" if value is None else str(value))
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)
        table.resizeColumnsToContents()

    def _fill_discogs_suggestions(
        self, service: DiscogsService, release_id: str
    ) -> None:
        suggestions = service.suggest_records(release_id)
        artists = repository_for(self.context, "Artists")

        table = self._discogs_suggest_table
        table.setRowCount(len(suggestions))
        for row_idx, suggestion in enumerate(suggestions):
            record = suggestion.record
            artist = (
                artists.get(record["ArtistID"])
                if record["ArtistID"] is not None
                else None
            )
            artist_name = (
                f"{artist['Name'] or ''} {artist['Surname'] or ''}".strip()
                if artist is not None
                else ""
            )
            values = [
                f"{round(suggestion.score * 100)}%",
                str(record["RecordID"]),
                record["Title"] or "",
                artist_name,
            ]
            for col_idx, value in enumerate(values):
                item = TableItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_idx, col_idx, item)
        table.resizeColumnsToContents()

        self._discogs_suggest_group.setTitle(
            f"Suggested records for this release ({len(suggestions)} found)"
        )

    def _run_discogs_lookup(self) -> None:
        if not self.context.started:
            return

        text = self._discogs_id_box.text()
        if not text.strip():
            self._discogs_status.setText("Type a Discogs ID or paste a release link.")
            return

        result = DiscogsService(self.context).lookup(text)
        if result is None:
            self._discogs_status.setText(
                f'No release found for "{text.strip()}".'
            )
            return

        release_id = result.release["release_id"]

        # Make sure the release is visible: switching the filter back
        # to "All" refreshes the list through its own signal.
        if self._discogs_filter.currentData() is not None:
            self._discogs_filter.setCurrentIndex(0)
        else:
            self._refresh_discogs()

        self._select_discogs_release(release_id)
        self._discogs_status.setText(f"Found release {release_id}.")

    def _import_discogs_export(self) -> None:
        """
        Bring a newer Discogs collection export (CSV) into the
        Discogs table: updates changed releases, adds new ones,
        deletes nothing. Shows what will happen and asks first.
        """

        if not self.context.started:
            return

        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Import a Discogs collection export",
            str(Path.home()),
            "CSV Files (*.csv);;All Files (*)",
        )
        if not filename:
            return

        importer = DiscogsImporter(self.context)
        try:
            preview = importer.preview(Path(filename))
        except DiscogsImportError as exc:
            self._discogs_status.setText(f"Import failed: {exc}")
            return

        if not preview.has_work:
            self._discogs_status.setText(
                "Nothing to import - the database already matches this file "
                f"({preview.unchanged_count} releases)."
            )
            return

        lines = [
            f"{len(preview.new_rows)} new release(s) will be added.",
            f"{len(preview.changes)} existing release(s) will be updated.",
            f"{preview.unchanged_count} release(s) are already up to date.",
        ]
        if preview.missing_count:
            lines.append(
                f"{preview.missing_count} release(s) in the database are not "
                "in this file; they will be kept."
            )
        if preview.problems:
            lines.append(
                f"{len(preview.problems)} row(s) in the file will be skipped."
            )
        lines.append("")
        lines.append("Nothing is deleted and no record links change. Continue?")

        answer = QMessageBox.question(
            self,
            "Import Discogs export",
            "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._discogs_status.setText("Import cancelled.")
            return

        try:
            result = importer.apply(preview)
        except DatabaseError as exc:
            self._discogs_status.setText(
                f"Import failed - nothing was changed: {exc}"
            )
            return

        self._refresh_discogs()
        self._discogs_status.setText(
            f"Imported: {result.inserted} new, {result.updated} updated."
        )

    def _on_discogs_release_double_clicked(self, row: int, _column: int) -> None:
        item = self._discogs_table.item(row, 0)
        if item is None:
            return

        release = self._discogs_releases.get(item.text())
        if release is None or release.get("RecordID") is None:
            self._discogs_status.setText("This release has no record yet.")
            return

        self._navigate_to_related_value(
            "Records", "RecordID", str(release["RecordID"])
        )

    def _link_selected_discogs_suggestion(self) -> None:
        release_id = self._selected_discogs_release_id()
        row = self._discogs_suggest_table.currentRow()
        record_item = (
            self._discogs_suggest_table.item(row, 1) if row >= 0 else None
        )

        if release_id is None or record_item is None:
            self._discogs_status.setText("Select a suggested record first.")
            return

        # Read the text now: _refresh_discogs() below rebuilds these
        # tables, which deletes the item this was read from.
        record_text = record_item.text()

        try:
            DiscogsService(self.context).confirm_match(
                release_id, int(record_text)
            )
        except (DatabaseError, ValueError) as exc:
            self._discogs_status.setText(f"Could not link: {exc}")
            return

        self._refresh_discogs()
        self._discogs_status.setText(
            f"Linked release {release_id} to record {record_text}."
        )

    # ========================================================
    # Window state and theme (remembered in the settings)
    # ========================================================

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

    # ========================================================
    # Cover (artwork) of the selected record
    # ========================================================

    def _current_record_id(self) -> int | None:
        """The selected record's ID, only when a Records row is selected."""

        if self.current_table != "Records" or self.current_row is None:
            return None

        primary_key = self.db.primary_key("Records")
        value = self.current_row.get(primary_key) if primary_key else None

        return value if isinstance(value, int) else None

    def _update_cover_panel(self) -> None:
        record_id = self._current_record_id()
        self.cover_group.setVisible(record_id is not None)

        if record_id is None:
            return

        self.cover_label.clear()
        path = ArtworkService().get(record_id)
        pixmap = QPixmap()

        if path is not None:
            try:
                # Read the bytes rather than QPixmap(path), so a cover
                # that was just replaced is never served from a cache.
                loaded = pixmap.loadFromData(path.read_bytes())
            except OSError:
                loaded = False
        else:
            loaded = False

        if loaded:
            self.cover_label.setPixmap(
                pixmap.scaled(
                    self.cover_label.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        elif path is not None:
            self.cover_label.setText("The cover file\ncannot be read")
        else:
            self.cover_label.setText("No cover\n(drop an image here)")

        self.cover_remove_button.setEnabled(path is not None)

    def _choose_cover(self) -> None:
        if self._current_record_id() is None:
            return

        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a cover image",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.gif *.bmp *.webp *.tif *.tiff);;"
            "All Files (*)",
        )
        if filename:
            self._set_cover(Path(filename))

    def _on_cover_dropped(self, filename: str) -> None:
        self._set_cover(Path(filename))

    def _set_cover(self, source: Path) -> None:
        record_id = self._current_record_id()
        if record_id is None:
            return

        try:
            ArtworkService().set_image(record_id, source)
        except ArtworkError as exc:
            self.message_label.setText(f"Cover not changed: {exc}")
            return

        self._update_cover_panel()
        self.message_label.setText("Cover updated.")

    def _remove_cover(self) -> None:
        record_id = self._current_record_id()
        if record_id is None or self.current_row is None:
            return

        primary_key = self.db.primary_key("Records") or "RecordID"
        answer = QMessageBox.question(
            self,
            "Remove cover",
            f"Remove the cover of "
            f"{self._record_description('Records', primary_key, self.current_row)}?"
            "\n\nThe image file is deleted and cannot be brought back.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            ArtworkService().remove(record_id)
        except OSError as exc:
            self.message_label.setText(f"Cover not removed: {exc}")
            return

        self._update_cover_panel()
        self.message_label.setText("Cover removed.")

    # ========================================================
    # Keyboard shortcuts
    # ========================================================
    #
    # Shortcuts act through the same buttons and handlers the mouse
    # uses, so the two can never behave differently. The Delete key is
    # bound to the record list only, and delete_record() asks for
    # confirmation, so neither the key nor the button deletes silently.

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

        self.refresh_button.setToolTip("Reload the data (F5)")
        self.new_button.setToolTip("Start a new record (Ctrl+N)")
        self.save_button.setToolTip("Save the record (Ctrl+S)")
        self.browse_export_button.setToolTip("Export the rows shown (Ctrl+E)")
        self.search_box.setToolTip("Filter the rows shown (Ctrl+F)")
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

    # ========================================================
    # Export (shared by Browse, Reports, and Search)
    # ========================================================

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