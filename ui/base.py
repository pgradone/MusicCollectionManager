"""
The base of every window mixin.

The window is one class built from several mixins (see main.py). Each
mixin uses attributes created in MainWindow.__init__ or in another
mixin, and calls methods defined in other mixins. This class declares
them all, so each file type-checks on its own. It contains no logic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import (
    QAction,
    QShortcut,
)
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QTableWidget,
    QTabWidget,
    QWidget,
)

from core.context import DatabaseContext
from core.database import BaseDatabaseManager
from core.settings import Settings
from services.delete_undo import DeleteUndo
from services.search_service import SearchResult

if TYPE_CHECKING:
    from ui.cover import ArtworkLabel


class WindowBase(QMainWindow):
    """Declarations shared by the window mixins (no behaviour)."""

    _browse_widget: QWidget
    _dashboard_labels: dict[str, QLabel]
    _dashboard_recent_table: QTableWidget
    _dashboard_widget: QWidget
    _deletions: DeleteUndo
    _discogs_detail_label: QLabel
    _discogs_export_button: QPushButton
    _discogs_filter: QComboBox
    _discogs_id_box: QLineEdit
    _discogs_link_button: QPushButton
    _discogs_releases: dict[str, dict[str, Any]]
    _discogs_status: QLabel
    _discogs_suggest_group: QGroupBox
    _discogs_suggest_table: QTableWidget
    _discogs_table: QTableWidget
    _discogs_tracks_group: QGroupBox
    _discogs_tracks_table: QTableWidget
    _discogs_widget: QWidget
    _escape_filters: list[QObject]
    _form_fk_links: dict[QWidget, tuple[str, str]]
    _global_search_box: QLineEdit
    _last_search_results: list[SearchResult]
    _pending_schedule_reselect: tuple[Any, set[Any]] | None
    _previous_table: Any
    _report_combo: QComboBox
    _report_summary_label: QLabel
    _report_table: QTableWidget
    _reports_export_button: QPushButton
    _reports_widget: QWidget
    _search_export_button: QPushButton
    _search_summary_label: QLabel
    _search_table: QTableWidget
    _search_widget: QWidget
    _shortcut_help_dialog: QDialog | None
    _shortcuts: dict[str, QShortcut]
    _subform_sort_state: dict[str, tuple[int, Qt.SortOrder]]
    _theme_actions: dict[str, QAction]
    browse_export_button: QPushButton
    clear_button: QPushButton
    column_names: list[str]
    column_types: dict[str, str]
    context: DatabaseContext
    cover_choose_button: QPushButton
    cover_group: QGroupBox
    cover_label: ArtworkLabel
    cover_remove_button: QPushButton
    current_row: dict[str, Any] | None
    current_table: Any
    db: BaseDatabaseManager
    delete_button: QPushButton
    form_fields: dict[str, QWidget]
    form_group: QGroupBox
    form_layout: QFormLayout
    main_tabs: QTabWidget
    message_label: QLabel
    new_button: QPushButton
    refresh_button: QPushButton
    related_tabs: QTabWidget
    save_button: QPushButton
    search_box: QLineEdit
    settings: Settings
    status_label: QLabel
    table_combo: QComboBox
    table_rows: list[dict[str, Any]]
    table_widget: QTableWidget
    undo_button: QPushButton

    if TYPE_CHECKING:
        # Methods that one mixin calls and another defines.
        def refresh_database(self) -> None:
            ...

        def _show_shortcut_help(self) -> None:
            ...

        def load_table_data(self, table_name: str | None = None) -> None:
            ...

        def _build_form_fields(self) -> None:
            ...

        def _clear_related_tabs(self) -> None:
            ...

        def _on_main_table_double_clicked(self, row: int, column: int) -> None:
            ...

        def _navigate_to_record(self, target_table: str, target_pk: str | None, table: QTableWidget, row: int) -> None:
            ...

        def _navigate_to_related_value(self, target_table: str, target_pk: str, pk_value: str) -> None:
            ...

        def _build_dashboard_tab(self) -> QWidget:
            ...

        def _refresh_dashboard(self) -> None:
            ...

        def _build_reports_tab(self) -> QWidget:
            ...

        def _run_selected_report(self) -> None:
            ...

        def _build_search_tab(self) -> QWidget:
            ...

        def _run_global_search(self) -> None:
            ...

        def _build_discogs_tab(self) -> QWidget:
            ...

        def _refresh_discogs(self) -> None:
            ...

        def _restore_window_geometry(self) -> None:
            ...

        def _restore_last_table(self) -> None:
            ...

        def _save_window_state(self) -> None:
            ...

        def _build_menu(self) -> None:
            ...

        def _update_cover_panel(self) -> None:
            ...

        def _choose_cover(self) -> None:
            ...

        def _on_cover_dropped(self, filename: str) -> None:
            ...

        def _remove_cover(self) -> None:
            ...

        def _install_shortcuts(self) -> None:
            ...

        def _export_table_widget(
            self,
            table_widget: QTableWidget,
            default_filename: str,
            title: str,
        ) -> None:
            ...

        def _update_related_tabs(self) -> None:
            ...

        def _build_schedule_subform(self, program_id: Any) -> QWidget:
            ...

        def _build_scheduled_programs_subform(self, song_id: Any) -> QWidget:
            ...

        def on_row_selected(self) -> None:
            ...

        def _populate_form_from_row(self, row: dict[str, Any]) -> None:
            ...

        def start_new_record(self) -> None:
            ...

        def clear_form(self) -> None:
            ...

        def save_record(self) -> None:
            ...

        def delete_record(self) -> None:
            ...

        def _undo_delete(self) -> None:
            ...

        @staticmethod
        def _record_description(
            table: str, primary_key: str, row: dict[str, Any]
        ) -> str:
            ...

        def filter_rows(self) -> None:
            ...
