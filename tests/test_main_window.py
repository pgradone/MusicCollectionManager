"""
=========================================================
Music Collection Manager
MainWindow Smoke Tests
=========================================================

Milestone 4A (1/N)

pytest tests for main.py's MainWindow - specifically the
schema-driven _related_relationships(), which replaced a
hardcoded per-table dict with core.relationships.
discover_relationships().

Read-only against the application's configured database
(the same one MainWindow itself connects to). No INSERT,
UPDATE, or DELETE operations are performed.

Requires a QApplication instance, since PySide6 widgets
cannot be constructed without one - even headlessly, with
QT_QPA_PLATFORM=offscreen set.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader
from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDropEvent,
    QKeyEvent,
    QKeySequence,
    QPalette,
    QShortcut,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
)

import config
from core.relationship_operations import link, list_related, unlink
from core.settings import Settings
from core.relationships import JUNCTION, discover_relationships
from main import REPORT_DEFINITIONS, SOFT_FOREIGN_KEYS, MainWindow
from services.artwork_service import ArtworkService
from services.discogs_service import DiscogsService
from services.program_service import ProgramService
from services.record_service import RecordService
from services.report_service import ReportService
from services.song_service import SongService
from theme import ThemeError, apply_theme, current_theme
from ui.shortcuts import SHORTCUT_HELP
from core.repository import repository_for

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE = PROJECT_ROOT / "tests" / "Musi_crud_test.db"


# ============================================================
# Fixtures
# ============================================================


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    """Provide a single QApplication instance for this module."""

    app = QApplication.instance()

    if not isinstance(app, QApplication):
        app = QApplication([])

    yield app


@pytest.fixture()
def window(qapp: QApplication) -> MainWindow:
    """Provide a constructed MainWindow, connected to the real database."""

    return MainWindow()


@pytest.fixture(autouse=True)
def isolated_artwork_folder(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """
    Point the artwork folder at a throwaway directory for EVERY test
    here. Window tests create and delete records, and record IDs in
    the test database overlap real ones: without this, deleting a
    test record could delete the cover of a real record that happens
    to have the same ID.
    """

    folder = tmp_path_factory.mktemp("artwork")
    monkeypatch.setattr(config, "ARTWORK_FOLDER", folder)
    return folder


@pytest.fixture(autouse=True)
def isolated_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """
    Keep every test away from the real settings.json (window size,
    last table, theme), and put the application back to the system
    look afterwards so a theme chosen in one test never leaks into the
    next one.
    """

    path = tmp_path_factory.mktemp("settings") / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_FILE", path)

    yield path

    app = QApplication.instance()
    if isinstance(app, QApplication):
        apply_theme(app, "system")

        # Windows made by a test would otherwise stay alive for the rest
        # of the run, and applying a stylesheet restyles every live
        # widget - which made the theme tests crawl. Free them now.
        for widget in QApplication.topLevelWidgets():
            widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture()
def crud_window(qapp: QApplication) -> Iterator[MainWindow]:
    """
    Provide a constructed MainWindow redirected to the dedicated CRUD
    test database, restoring the singleton's original database path
    afterwards so later tests are unaffected.
    """

    if not TEST_DATABASE.exists():
        raise FileNotFoundError(
            f"Test database not found:\n{TEST_DATABASE}"
        )

    win = MainWindow()
    original_path = win.db.database

    win.db.database = TEST_DATABASE
    win.context.refresh_schema()

    try:
        yield win
    finally:
        win.db.database = original_path


# ============================================================
# _related_relationships: junction relationships are discovered
# ============================================================


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        ("Artists", {("Songs", "Sing")}),
        (
            "Songs",
            {
                ("Artists", "Sing"),
                ("Records", "Contain"),
                ("Styles", "Belong"),
                ("Programs scheduling this Song", "ScheduledPrograms"),
            },
        ),
        ("Records", {("Songs", "Contain")}),
        ("Styles", {("Songs", "Belong")}),
        ("Programs", {("Schedule", "Schedule")}),
    ],
)
def test_related_relationships_matches_expected_set(
    window: MainWindow,
    table: str,
    expected: set[tuple[str, str]],
) -> None:
    window.current_table = table

    assert set(window._related_relationships()) == expected


def test_related_relationships_empty_before_table_selected(
    window: MainWindow,
) -> None:
    window.current_table = ""

    assert window._related_relationships() == []


# ============================================================
# Full load path: tabs build without error for every main table
# ============================================================


@pytest.mark.parametrize(
    ("table", "expected_tab_titles"),
    [
        ("Artists", {"Songs"}),
        (
            "Songs",
            {"Styles", "Records", "Artists", "Programs scheduling this Song"},
        ),
        ("Records", {"Songs"}),
        ("Styles", {"Songs"}),
        ("Programs", {"Schedule"}),
    ],
)
def test_load_table_data_builds_expected_tabs(
    window: MainWindow,
    table: str,
    expected_tab_titles: set[str],
) -> None:
    window.load_table_data(table)

    tab_titles = {
        window.related_tabs.tabText(i)
        for i in range(window.related_tabs.count())
    }

    assert tab_titles == expected_tab_titles
    assert len(window.table_rows) > 0

# ============================================================
# Junction UI write paths (Milestone 4A (2/N))
# ============================================================
#
# These run against the dedicated CRUD test database and clean up
# whatever they create, exactly like tests/test_services.py.


def _sing_relationship(window: MainWindow):
    return next(
        r
        for r in discover_relationships(
            window.context, "Artists", soft_foreign_keys=SOFT_FOREIGN_KEYS
        )
        if r.kind == JUNCTION and r.target_table == "Songs"
    )


def _contain_relationship(window: MainWindow):
    return next(
        r
        for r in discover_relationships(
            window.context, "Records", soft_foreign_keys=SOFT_FOREIGN_KEYS
        )
        if r.kind == JUNCTION and r.target_table == "Songs"
    )


def test_add_junction_relation_creates_link(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    songs = repository_for(crud_window.context, "Songs")
    existing_song = songs.all(limit=1)[0]

    artist_id = artists.insert({"Surname": "AddViaUI"}, commit=True)
    relationship = _sing_relationship(crud_window)

    def fake_exec(dialog: QDialog) -> QDialog.DialogCode:
        list_widget = dialog.findChild(QListWidget)
        assert list_widget is not None
        # The dialog lists every song ordered by SongID - select
        # whichever row corresponds to our known existing_song.
        for i in range(list_widget.count()):
            if list_widget.item(i).text().startswith(
                str(existing_song["SongID"])
            ):
                list_widget.setCurrentRow(i)
                break
        return QDialog.DialogCode.Accepted

    try:
        crud_window.load_table_data("Artists")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ArtistID"] == artist_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None

        with patch.object(QDialog, "exec", fake_exec):
            crud_window._add_junction_relation(
                relationship, artist_id, False, table_widget
            )

        linked = list_related(crud_window.context, relationship, artist_id)
        assert [row["SongID"] for row in linked] == [
            existing_song["SongID"]
        ]
    finally:
        unlink(
            crud_window.context, relationship, artist_id, existing_song["SongID"]
        )
        artists.delete(artist_id, commit=True)


def test_delete_junction_relation_removes_link(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    songs = repository_for(crud_window.context, "Songs")
    existing_song = songs.all(limit=1)[0]

    artist_id = artists.insert({"Surname": "DeleteViaUI"}, commit=True)
    relationship = _sing_relationship(crud_window)
    link(crud_window.context, relationship, artist_id, existing_song["SongID"])

    try:
        crud_window.load_table_data("Artists")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ArtistID"] == artist_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None
        table_widget.selectRow(0)

        display_columns = ["SongID", "Title", "BPM", "Year", "Time"]
        crud_window._delete_junction_relation(
            relationship, artist_id, display_columns, table_widget
        )

        assert (
            list_related(crud_window.context, relationship, artist_id) == []
        )
    finally:
        artists.delete(artist_id, commit=True)


def test_contain_has_no_swap_or_renumber_controls(
    crud_window: MainWindow,
) -> None:
    """
    Contain.Position is free text (vinyl-side labels like "A1"), not
    a number - the generic subform must not offer numeric-only Move
    Up/Down/Renumber controls for it, since blindly swapping such
    values would silently corrupt them.
    """

    records = repository_for(crud_window.context, "Records")
    songs = repository_for(crud_window.context, "Songs")
    existing_song = songs.all(limit=1)[0]

    record_id = records.insert({"Title": "NoSwapButtonsUITest"}, commit=True)
    relationship = _contain_relationship(crud_window)
    link(
        crud_window.context, relationship, record_id, existing_song["SongID"],
        extra_values={"Position": "A1"},
    )

    try:
        crud_window.load_table_data("Records")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["RecordID"] == record_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        buttons = {
            b.text() for b in tab_widget.findChildren(QPushButton)
        }
        assert "Move Up" not in buttons
        assert "Move Down" not in buttons
        assert "Renumber" not in buttons
        assert "Add" in buttons
        assert "Remove" in buttons
    finally:
        unlink(crud_window.context, relationship, record_id, existing_song["SongID"])
        records.delete(record_id, commit=True)


def test_contain_position_cell_is_directly_editable(
    crud_window: MainWindow,
) -> None:
    """
    Since Position is free text, a user must be able to type
    directly into the cell - editing it should save through
    _set_junction_field the same way the old numeric spinbox did.
    """

    records = repository_for(crud_window.context, "Records")
    songs = repository_for(crud_window.context, "Songs")
    existing_song = songs.all(limit=1)[0]

    record_id = records.insert({"Title": "EditPositionUITest"}, commit=True)
    relationship = _contain_relationship(crud_window)
    link(
        crud_window.context, relationship, record_id, existing_song["SongID"],
        extra_values={"Position": "A1"},
    )

    try:
        crud_window.load_table_data("Records")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["RecordID"] == record_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None

        position_col = 0  # "Position" is the sole extra column, first
        item = table_widget.item(0, position_col)
        assert item is not None
        assert bool(item.flags() & Qt.ItemFlag.ItemIsEditable)

        item.setText("B7")  # simulates the user typing a new label

        positions = {
            row["SongID"]: row["Position"]
            for row in list_related(crud_window.context, relationship, record_id)
        }
        assert positions[existing_song["SongID"]] == "B7"
    finally:
        unlink(crud_window.context, relationship, record_id, existing_song["SongID"])
        records.delete(record_id, commit=True)


def test_schedule_has_move_up_and_move_down_controls(
    crud_window: MainWindow,
) -> None:
    """
    Schedule.Position is a genuine integer and part of the primary
    key - unlike Contain, it should have real Move Up/Down controls.
    """

    programs_repo = repository_for(crud_window.context, "Programs")
    songs = repository_for(crud_window.context, "Songs")
    existing_song = songs.all(limit=1)[0]
    program_id = programs_repo.insert(
        {"ProgName": "MoveButtonsUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(program_id, 1.0, song_id=existing_song["SongID"])

    try:
        idx = crud_window.table_combo.findText("Programs")
        crud_window.table_combo.setCurrentIndex(idx)
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ProgramID"] == program_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        buttons = {
            b.text() for b in tab_widget.findChildren(QPushButton)
        }
        assert "Move Up" in buttons
        assert "Move Down" in buttons
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def _select_schedule_rows_by_song(
    table_widget: QTableWidget, song_ids: set[Any]
) -> None:
    """Select every row in a Schedule table whose SongID (col 1) matches."""

    selection_model = table_widget.selectionModel()
    target_texts = {str(s) for s in song_ids}
    for row in range(table_widget.rowCount()):
        item = table_widget.item(row, 1)
        if item is not None and item.text() in target_texts:
            selection_model.select(
                table_widget.model().index(row, 0),
                selection_model.SelectionFlag.Select
                | selection_model.SelectionFlag.Rows,
            )


def _schedule_table_widget(
    crud_window: MainWindow, program_id: Any
) -> QTableWidget:
    idx = crud_window.table_combo.findText("Programs")
    crud_window.table_combo.setCurrentIndex(idx)
    row_idx = next(
        r
        for r in range(len(crud_window.table_rows))
        if crud_window.table_rows[r]["ProgramID"] == program_id
    )
    crud_window.table_widget.selectRow(row_idx)

    tab_widget = crud_window.related_tabs.widget(0)
    assert tab_widget is not None
    table_widget = tab_widget.findChild(QTableWidget)
    assert table_widget is not None
    return table_widget


def test_move_selected_schedule_rows_single_row(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs = repository_for(crud_window.context, "Songs")
    song_a, song_b = songs.all(limit=2)

    program_id = programs_repo.insert(
        {"ProgName": "MoveScheduleSingleUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(program_id, 1.0, song_id=song_a["SongID"])
    program_service.add_song(program_id, 2.0, song_id=song_b["SongID"])

    try:
        table_widget = _schedule_table_widget(crud_window, program_id)
        table_widget.selectRow(0)  # song_a, currently Position 1

        crud_window._move_selected_schedule_rows(program_id, table_widget, 1)

        positions = {
            entry["SongID"]: entry["Position"]
            for entry in program_service.schedule_for_program(program_id)
        }
        assert positions[song_a["SongID"]] == 2.0
        assert positions[song_b["SongID"]] == 1.0
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def test_move_selected_schedule_rows_non_adjacent_selection(
    crud_window: MainWindow,
) -> None:
    """
    Selecting two non-adjacent rows (e.g. the 2nd and 4th of five)
    and clicking Move Up must move each independently, matching
    ProgramService.move_selected()'s own behaviour - not just move
    whichever row happened to be first in the selection.
    """

    programs_repo = repository_for(crud_window.context, "Programs")
    songs = repository_for(crud_window.context, "Songs")
    labelled = songs.all(limit=5)

    program_id = programs_repo.insert(
        {"ProgName": "MoveScheduleNonAdjacentUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    for index, song in enumerate(labelled, start=1):
        program_service.add_song(program_id, float(index), song_id=song["SongID"])

    try:
        table_widget = _schedule_table_widget(crud_window, program_id)

        # Select rows 1 and 3 (0-indexed) - the 2nd and 4th songs.
        _select_schedule_rows_by_song(
            table_widget, {labelled[1]["SongID"], labelled[3]["SongID"]}
        )

        crud_window._move_selected_schedule_rows(program_id, table_widget, -1)

        schedule = sorted(
            program_service.schedule_for_program(program_id),
            key=lambda e: e["Position"],
        )
        song_id_order = [entry["SongID"] for entry in schedule]
        expected_order = [
            labelled[1]["SongID"],  # B moved to position 1
            labelled[0]["SongID"],  # A displaced to position 2
            labelled[3]["SongID"],  # D moved to position 3
            labelled[2]["SongID"],  # C displaced to position 4
            labelled[4]["SongID"],  # E untouched
        ]
        assert song_id_order == expected_order
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def test_move_selected_schedule_rows_keeps_selection_after_reload(
    crud_window: MainWindow,
) -> None:
    """
    After Move Up/Down triggers a reload, the same rows (at their
    new positions) must remain selected - otherwise the user has to
    re-select before every click, which is exactly what was reported.
    """

    programs_repo = repository_for(crud_window.context, "Programs")
    songs = repository_for(crud_window.context, "Songs")
    song_a, song_b = songs.all(limit=2)

    program_id = programs_repo.insert(
        {"ProgName": "MoveScheduleReselectUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(program_id, 1.0, song_id=song_a["SongID"])
    program_service.add_song(program_id, 2.0, song_id=song_b["SongID"])

    try:
        table_widget = _schedule_table_widget(crud_window, program_id)
        table_widget.selectRow(1)  # song_b, currently Position 2

        crud_window._move_selected_schedule_rows(program_id, table_widget, -1)

        # The subform was rebuilt by the reload - fetch the new table.
        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        rebuilt_table = tab_widget.findChild(QTableWidget)
        assert rebuilt_table is not None

        selected_rows = {
            index.row()
            for index in rebuilt_table.selectionModel().selectedRows()
        }
        assert len(selected_rows) == 1
        selected_row = next(iter(selected_rows))
        song_id_item = rebuilt_table.item(selected_row, 1)
        assert song_id_item is not None
        assert int(song_id_item.text()) == song_b["SongID"]
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


# ============================================================
# Direct-relationship (FK) double-click navigation (Milestone 4A (3/N))
# ============================================================


def test_direct_cell_links_matches_expected_per_table(
    window: MainWindow,
) -> None:
    expected = {
        "Artists": {},
        "Songs": {},
        "Records": {"ArtistID": "Artists"},
        "Styles": {},
        "Programs": {},
    }

    for table, links in expected.items():
        window.current_table = table
        assert window._direct_cell_links() == links


def _select_table_via_combo(window: MainWindow, table: str) -> None:
    """
    Switch tables the way a real user would - through the combo box -
    so window.table_combo and window.current_table stay in sync.
    Calling load_table_data() directly leaves the combo pointed at
    its old selection, which breaks _navigate_to_related_value()'s
    own findText()-based lookup.
    """

    index = window.table_combo.findText(table)
    assert index >= 0
    window.table_combo.setCurrentIndex(index)


def test_grid_double_click_navigates_to_linked_artist(
    window: MainWindow,
) -> None:
    _select_table_via_combo(window, "Records")

    row_index, artist_id = next(
        (r, row["ArtistID"])
        for r, row in enumerate(window.table_rows)
        if row.get("ArtistID")
    )
    col = window.column_names.index("ArtistID")

    window._on_main_table_double_clicked(row_index, col)

    assert window.current_table == "Artists"
    assert window.current_row is not None
    assert window.current_row["ArtistID"] == artist_id


def test_form_field_double_click_navigates_to_linked_artist(
    window: MainWindow,
) -> None:
    _select_table_via_combo(window, "Records")

    row_index, artist_id = next(
        (r, row["ArtistID"])
        for r, row in enumerate(window.table_rows)
        if row.get("ArtistID")
    )
    window.table_widget.selectRow(row_index)

    window._on_form_field_double_clicked("ArtistID", "Artists")

    assert window.current_table == "Artists"
    assert window.current_row is not None
    assert window.current_row["ArtistID"] == artist_id


def _set_form_field_text(window: MainWindow, field_name: str, text: str) -> None:
    """
    Set text on a form field, narrowing the QWidget type first.
    form_fields is typed dict[str, QWidget] since fields can be
    QLineEdit, QSpinBox, QDoubleSpinBox, or QDateEdit - every real
    field used by these tests is a QLineEdit.
    """

    field = window.form_fields[field_name]
    assert isinstance(field, QLineEdit)
    field.setText(text)


# ============================================================
# Master-table CRUD (Milestone 4A (4/N))
# ============================================================
#
# These run against the dedicated CRUD test database and clean up
# whatever they create, exactly like the junction UI tests above.


def test_save_record_inserts_new_row(crud_window: MainWindow) -> None:
    artists = repository_for(crud_window.context, "Artists")

    crud_window.load_table_data("Artists")
    crud_window.start_new_record()
    _set_form_field_text(crud_window, "Surname", "InsertUITest")
    _set_form_field_text(crud_window, "Name", "Alex")
    crud_window.save_record()

    try:
        new_row = next(
            row
            for row in crud_window.table_rows
            if row["Surname"] == "InsertUITest"
        )
        assert new_row["Name"] == "Alex"
    finally:
        row = artists.find({"Surname": "InsertUITest"})
        if row:
            artists.delete(row[0]["ArtistID"], commit=True)


def test_save_record_updates_existing_row(crud_window: MainWindow) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "UpdateUITest"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ArtistID"] == artist_id
        )
        crud_window.table_widget.selectRow(row_idx)
        assert crud_window.current_row is not None
        assert crud_window.current_row["ArtistID"] == artist_id

        _set_form_field_text(crud_window, "Surname", "UpdateUITestChanged")
        crud_window.save_record()

        updated = artists.require(artist_id)
        assert updated["Surname"] == "UpdateUITestChanged"
    finally:
        artists.delete(artist_id, commit=True)


def test_delete_record_removes_row(crud_window: MainWindow) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "DeleteUITest"}, commit=True)

    crud_window.load_table_data("Artists")
    row_idx = next(
        r
        for r in range(len(crud_window.table_rows))
        if crud_window.table_rows[r]["ArtistID"] == artist_id
    )
    crud_window.table_widget.selectRow(row_idx)

    with patch(
        "PySide6.QtWidgets.QMessageBox.question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        crud_window.delete_record()

    assert artists.get(artist_id) is None


# ============================================================
# Schedule UI (Milestone 4B): add/delete/reposition + reverse lookup
# ============================================================
#
# Schedule doesn't fit the generic junction/direct model (its own PK
# includes Position, and SongID is a soft FK), so this stays on
# ProgramService/SongService rather than the generic relationship
# layer - these tests run against the CRUD test database.


def test_add_schedule_song_auto_fills_bpm_and_year(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs_repo = repository_for(crud_window.context, "Songs")
    existing_song = next(
        s for s in songs_repo.all(limit=50) if s["BPM"] is not None
    )
    program_id = programs_repo.insert(
        {"ProgName": "AddScheduleUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)

    def fake_exec(dialog: QDialog) -> QDialog.DialogCode:
        list_widget = dialog.findChild(QListWidget)
        assert list_widget is not None
        for i in range(list_widget.count()):
            if list_widget.item(i).text().startswith(
                str(existing_song["SongID"])
            ):
                list_widget.setCurrentRow(i)
                break
        return QDialog.DialogCode.Accepted

    try:
        idx = crud_window.table_combo.findText("Programs")
        crud_window.table_combo.setCurrentIndex(idx)
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ProgramID"] == program_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None

        with patch.object(QDialog, "exec", fake_exec):
            crud_window._add_schedule_song(program_id, table_widget)

        scheduled = program_service.schedule_for_program(program_id)
        assert len(scheduled) == 1
        assert scheduled[0]["SongID"] == existing_song["SongID"]
        assert scheduled[0]["BPM"] == existing_song["BPM"]
        assert scheduled[0]["Year"] == existing_song["Year"]
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def test_set_schedule_position_handles_repeated_edits(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs_repo = repository_for(crud_window.context, "Songs")
    existing_song = songs_repo.all(limit=1)[0]
    program_id = programs_repo.insert(
        {"ProgName": "RepositionScheduleUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(
        program_id, 1.0, song_id=existing_song["SongID"]
    )

    try:
        crud_window._set_schedule_position(
            program_id, existing_song["SongID"], 5
        )
        crud_window._set_schedule_position(
            program_id, existing_song["SongID"], 7
        )

        scheduled = program_service.schedule_for_program(program_id)
        assert len(scheduled) == 1
        assert scheduled[0]["Position"] == 7.0
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def test_delete_schedule_entry_removes_slot(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs_repo = repository_for(crud_window.context, "Songs")
    existing_song = songs_repo.all(limit=1)[0]
    program_id = programs_repo.insert(
        {"ProgName": "DeleteScheduleUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(
        program_id, 1.0, song_id=existing_song["SongID"]
    )

    try:
        idx = crud_window.table_combo.findText("Programs")
        crud_window.table_combo.setCurrentIndex(idx)
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ProgramID"] == program_id
        )
        crud_window.table_widget.selectRow(row_idx)

        tab_widget = crud_window.related_tabs.widget(0)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None
        table_widget.selectRow(0)

        crud_window._delete_schedule_entry(program_id, table_widget)

        assert program_service.schedule_for_program(program_id) == []
    finally:
        programs_repo.delete(program_id, commit=True)


def test_scheduled_programs_subform_shows_this_program(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs_repo = repository_for(crud_window.context, "Songs")
    existing_song = songs_repo.all(limit=1)[0]
    program_id = programs_repo.insert(
        {"ProgName": "ReverseLookupUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(
        program_id, 3.0, song_id=existing_song["SongID"]
    )

    try:
        idx = crud_window.table_combo.findText("Songs")
        crud_window.table_combo.setCurrentIndex(idx)
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["SongID"]
            == existing_song["SongID"]
        )
        crud_window.table_widget.selectRow(row_idx)

        # The "Programs scheduling this Song" tab is always last.
        last_tab_index = crud_window.related_tabs.count() - 1
        tab_widget = crud_window.related_tabs.widget(last_tab_index)
        assert tab_widget is not None
        table_widget = tab_widget.findChild(QTableWidget)
        assert table_widget is not None

        program_ids_shown = set()
        for r in range(table_widget.rowCount()):
            item = table_widget.item(r, 1)
            if item is not None:
                program_ids_shown.add(int(item.text()))
        assert program_id in program_ids_shown
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


# ============================================================
# Dashboard and Reports tabs (Milestone 5A (3/N))
# ============================================================
#
# Read-only against the real database, like the other window-level
# tests above - these verify the UI layer correctly reflects what
# ReportService computes, not the computations themselves (already
# covered by tests/test_report_service.py).


def test_main_tabs_has_five_tabs(window: MainWindow) -> None:
    assert window.main_tabs.count() == 5
    assert [
        window.main_tabs.tabText(i) for i in range(window.main_tabs.count())
    ] == ["Browse", "Dashboard", "Reports", "Search", "Discogs"]


def test_dashboard_matches_report_service(window: MainWindow) -> None:
    window.main_tabs.setCurrentIndex(1)

    reports = ReportService(window.context)
    stats = reports.dashboard_stats()

    assert str(stats.artist_count) in window._dashboard_labels["counts"].text()
    assert str(stats.song_count) in window._dashboard_labels["counts"].text()
    assert (
        window._dashboard_recent_table.rowCount()
        == len(stats.recently_added_programs)
    )


def test_dashboard_refreshes_on_tab_switch(window: MainWindow) -> None:
    assert window._dashboard_recent_table.rowCount() == 0

    window.main_tabs.setCurrentIndex(1)

    assert window._dashboard_recent_table.rowCount() > 0


@pytest.mark.parametrize(
    "definition_index", range(len(REPORT_DEFINITIONS))
)
def test_report_row_count_matches_report_service(
    window: MainWindow, definition_index: int
) -> None:
    definition = REPORT_DEFINITIONS[definition_index]
    reports = ReportService(window.context)

    window.main_tabs.setCurrentIndex(2)
    window._report_combo.setCurrentIndex(definition_index)

    raw = getattr(reports, definition.method_name)()
    if definition.method_name == "duplicate_artists":
        expected_rows = sum(len(group) for group in raw)
    else:
        expected_rows = len(raw)

    assert window._report_table.rowCount() == expected_rows


def test_reports_refreshes_on_tab_switch(crud_window: MainWindow) -> None:
    songs = repository_for(crud_window.context, "Songs")
    song_id = songs.insert(
        {"Title": "ZzzReportsRefreshUITest"}, commit=True
    )

    try:
        assert crud_window._report_table.rowCount() == 0

        crud_window.main_tabs.setCurrentIndex(2)

        assert crud_window._report_table.rowCount() > 0
    finally:
        songs.delete(song_id, commit=True)


def test_report_double_click_navigates_to_browse_tab(
    crud_window: MainWindow,
) -> None:
    songs = repository_for(crud_window.context, "Songs")
    song_id = songs.insert(
        {"Title": "ZzzReportNavigateUITest"}, commit=True
    )

    try:
        crud_window.load_table_data("Songs")

        crud_window.main_tabs.setCurrentIndex(2)
        crud_window._report_combo.setCurrentIndex(0)  # Songs without an Artist

        matching_row = None
        for r in range(crud_window._report_table.rowCount()):
            cell = crud_window._report_table.item(r, 0)
            if cell is not None and cell.text() == str(song_id):
                matching_row = r
                break
        assert matching_row is not None

        crud_window._on_report_row_double_clicked(matching_row, 0)

        assert crud_window.main_tabs.currentIndex() == 0
        assert crud_window.current_table == "Songs"
        assert crud_window.current_row is not None
        assert crud_window.current_row["SongID"] == song_id
    finally:
        songs.delete(song_id, commit=True)


# ============================================================
# Search tab (Milestone 5B (2/N))
# ============================================================
#
# These run against the dedicated CRUD test database and clean up
# whatever they create, exactly like the other crud_window tests.


def test_global_search_finds_matches_across_tables(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    songs = repository_for(crud_window.context, "Songs")
    records = repository_for(crud_window.context, "Records")
    programs = repository_for(crud_window.context, "Programs")
    styles = repository_for(crud_window.context, "Styles")

    needle = "ZzzGlobalSearchUITest"
    artist_id = artists.insert({"Surname": needle}, commit=True)
    song_id = songs.insert({"Title": needle}, commit=True)
    record_id = records.insert({"Title": needle}, commit=True)
    program_id = programs.insert({"ProgName": needle}, commit=True)
    style_id = styles.insert({"Label": needle}, commit=True)

    try:
        crud_window.main_tabs.setCurrentIndex(3)  # Search
        crud_window._global_search_box.setText(needle)
        crud_window._run_global_search()

        assert crud_window._search_table.rowCount() == 5

        found: dict[str, str] = {}
        for r in range(crud_window._search_table.rowCount()):
            table_item = crud_window._search_table.item(r, 0)
            id_item = crud_window._search_table.item(r, 2)
            assert table_item is not None
            assert id_item is not None
            found[table_item.text()] = id_item.text()
        assert found["Artists"] == str(artist_id)
        assert found["Songs"] == str(song_id)
        assert found["Records"] == str(record_id)
        assert found["Programs"] == str(program_id)
        assert found["Styles"] == str(style_id)
        assert f"5 result(s)" in crud_window._search_summary_label.text()
    finally:
        artists.delete(artist_id, commit=True)
        songs.delete(song_id, commit=True)
        records.delete(record_id, commit=True)
        programs.delete(program_id, commit=True)
        styles.delete(style_id, commit=True)


def test_global_search_blank_query_shows_no_results(
    crud_window: MainWindow,
) -> None:
    crud_window.main_tabs.setCurrentIndex(3)
    crud_window._global_search_box.setText("")
    crud_window._run_global_search()

    assert crud_window._search_table.rowCount() == 0
    assert "Type something" in crud_window._search_summary_label.text()


def test_search_row_double_click_navigates_to_browse_tab(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    needle = "ZzzSearchNavigateUITest"
    artist_id = artists.insert({"Surname": needle}, commit=True)

    try:
        # crud_window redirects to the CRUD test database after
        # MainWindow() already loaded Artists from the production
        # one, and table_combo is still sitting on "Artists" from
        # that initial load - so _navigate_to_related_value's own
        # setCurrentIndex() call later is a no-op (Qt doesn't re-fire
        # on an unchanged value) and won't refresh table_rows itself.
        # Force a fresh load now, after inserting, so the Browse grid
        # already contains the new artist before navigation runs.
        crud_window.load_table_data("Artists")

        crud_window.main_tabs.setCurrentIndex(3)
        crud_window._global_search_box.setText(needle)
        crud_window._run_global_search()

        assert crud_window._search_table.rowCount() == 1

        crud_window._on_search_row_double_clicked(0, 0)

        assert crud_window.main_tabs.currentIndex() == 0
        assert crud_window.current_table == "Artists"
        assert crud_window.current_row is not None
        assert crud_window.current_row["ArtistID"] == artist_id
    finally:
        artists.delete(artist_id, commit=True)


# ============================================================
# Export (Milestone 5C (2/N)): Browse, Reports, Search
# ============================================================
#
# These patch QFileDialog.getSaveFileName so no real dialog ever
# opens, and (where relevant) patch QMessageBox so a blocking modal
# never waits for a click that can't come in an automated test.


def test_browse_export_writes_all_loaded_rows(
    window: MainWindow, tmp_path: Path
) -> None:
    window.load_table_data("Styles")
    export_path = tmp_path / "styles.csv"

    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        window._export_table_widget(window.table_widget, "styles.csv", "Styles")

    with open(export_path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == len(window.table_rows)
    assert rows[0]["Label"] == window.table_rows[0]["Label"]


def test_browse_export_respects_active_filter(
    window: MainWindow, tmp_path: Path
) -> None:
    """
    filter_rows() hides rows with setRowHidden() without touching
    table_rows - export must follow what's visible, not the full
    underlying dataset, or a deliberately filtered export would
    silently include everything anyway.
    """

    window.load_table_data("Styles")
    sample_label = window.table_rows[0]["Label"]
    window.search_box.setText(sample_label)
    window.filter_rows()

    visible_count = sum(
        1
        for row in range(window.table_widget.rowCount())
        if not window.table_widget.isRowHidden(row)
    )
    assert visible_count < len(window.table_rows)

    export_path = tmp_path / "filtered.csv"
    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        window._export_table_widget(window.table_widget, "styles.csv", "Styles")

    with open(export_path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == visible_count


def test_reports_export_to_excel(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    songs = repository_for(crud_window.context, "Songs")
    song_id = songs.insert(
        {"Title": "ZzzReportsExportUITest"}, commit=True
    )

    try:
        crud_window.main_tabs.setCurrentIndex(2)
        crud_window._report_combo.setCurrentIndex(0)  # Songs without an Artist
        report_rows = crud_window._report_table.rowCount()
        assert report_rows > 0

        export_path = tmp_path / "report.xlsx"
        with patch(
            "PySide6.QtWidgets.QFileDialog.getSaveFileName",
            return_value=(str(export_path), ""),
        ):
            crud_window._export_table_widget(
                crud_window._report_table,
                "report.csv",
                crud_window._report_combo.currentText(),
            )

        workbook = load_workbook(export_path)
        worksheet = workbook.active
        assert worksheet is not None
        assert worksheet.max_row - 1 == report_rows
        assert worksheet.title == "Songs without an Artist"
    finally:
        songs.delete(song_id, commit=True)


def test_search_export_to_pdf(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    needle = "ZzzSearchExportUITest"
    artist_id = artists.insert({"Surname": needle}, commit=True)

    try:
        crud_window.main_tabs.setCurrentIndex(3)
        crud_window._global_search_box.setText(needle)
        crud_window._run_global_search()
        assert crud_window._search_table.rowCount() == 1

        export_path = tmp_path / "search.pdf"
        with patch(
            "PySide6.QtWidgets.QFileDialog.getSaveFileName",
            return_value=(str(export_path), ""),
        ):
            crud_window._export_table_widget(
                crud_window._search_table, "search_results.csv", "Search Results"
            )

        text = PdfReader(export_path).pages[0].extract_text()
        assert "Search Results" in text
        assert needle in text
    finally:
        artists.delete(artist_id, commit=True)


def test_export_shows_message_when_nothing_to_export(
    window: MainWindow,
) -> None:
    window.main_tabs.setCurrentIndex(3)
    window._global_search_box.setText("")
    window._run_global_search()
    assert window._search_table.rowCount() == 0

    with patch("PySide6.QtWidgets.QMessageBox.information") as mock_information:
        window._export_table_widget(window._search_table, "x.csv", "X")
        mock_information.assert_called_once()


def test_export_cancelled_dialog_does_nothing(
    window: MainWindow, tmp_path: Path
) -> None:
    window.load_table_data("Styles")

    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName", return_value=("", "")
    ):
        # Should return cleanly without attempting to write anything.
        window._export_table_widget(window.table_widget, "styles.csv", "Styles")

    assert list(tmp_path.iterdir()) == []


def test_export_unsupported_extension_warns_and_writes_nothing(
    window: MainWindow, tmp_path: Path
) -> None:
    window.load_table_data("Styles")
    export_path = tmp_path / "styles.txt"

    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        with patch("PySide6.QtWidgets.QMessageBox.warning") as mock_warning:
            window._export_table_widget(
                window.table_widget, "styles.csv", "Styles"
            )
            mock_warning.assert_called_once()

    assert not export_path.exists()


# ============================================================
# Discogs tab (Milestone 6A (2/N))
# ============================================================
#
# Synthetic release ids start with "99" and have six digits, e.g.
# "990101". Rows are created in the CRUD test database and removed
# again; QMessageBox is never reached (the tab reports problems in
# its status label), so nothing here can block on a dialog.

DISCOGS_TAB_INDEX = 4


def _make_discogs_fixture(
    context: Any, release_id: str, tag: str, *, linked: bool
) -> tuple[int, int, int | None]:
    """Create artist + record + release (+ one track and the link)."""

    artists = repository_for(context, "Artists")
    songs = repository_for(context, "Songs")
    records = RecordService(context)

    artist_id = artists.insert({"Surname": f"Zzz{tag}"}, commit=True)
    record_id = records.create(title=f"Zzz{tag} Title", artist_id=artist_id)
    repository_for(context, "Discogs").insert(
        {
            "ID": 990000 + int(release_id[2:]),
            "release_id": release_id,
            "Artist": f"Zzz{tag}",
            "Title": f"Zzz{tag} Title",
        },
        commit=True,
    )

    song_id = None
    if linked:
        song_id = songs.insert({"Title": f"Zzz{tag} Song"}, commit=True)
        records.add_track(record_id, song_id, position="A1")
        records.link_discogs(record_id, release_id)

    return artist_id, record_id, song_id


def _drop_discogs_fixture(
    context: Any,
    release_id: str,
    artist_id: int,
    record_id: int,
    song_id: int | None,
) -> None:
    records = RecordService(context)
    records.unlink_discogs(record_id)
    if song_id is not None:
        records.remove_track(record_id, song_id)
        repository_for(context, "Songs").delete(song_id, commit=True)
    records.delete(record_id)
    repository_for(context, "Artists").delete(artist_id, commit=True)
    repository_for(context, "Discogs").delete(release_id, commit=True)


def test_discogs_tab_loads_releases_when_opened(window: MainWindow) -> None:
    assert window._discogs_table.rowCount() == 0

    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)

    expected = len(DiscogsService(window.context).list_releases())
    assert expected > 0
    assert window._discogs_table.rowCount() == expected


def test_discogs_filter_splits_linked_and_unlinked(window: MainWindow) -> None:
    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    service = DiscogsService(window.context)

    window._discogs_filter.setCurrentIndex(1)
    assert window._discogs_table.rowCount() == len(
        service.list_releases(linked=True)
    )

    window._discogs_filter.setCurrentIndex(2)
    assert window._discogs_table.rowCount() == len(
        service.list_releases(linked=False)
    )


def test_discogs_lookup_unknown_id_is_reported(window: MainWindow) -> None:
    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    window._discogs_id_box.setText("999999999")
    window._run_discogs_lookup()

    assert "No release found" in window._discogs_status.text()


def test_discogs_lookup_blank_input_asks_for_an_id(window: MainWindow) -> None:
    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    window._discogs_id_box.setText("   ")
    window._run_discogs_lookup()

    assert "Type a Discogs ID" in window._discogs_status.text()


def test_discogs_lookup_shows_record_and_tracks(
    crud_window: MainWindow,
) -> None:
    context = crud_window.context
    artist_id, record_id, song_id = _make_discogs_fixture(
        context, "990101", "DiscogsTabLinked", linked=True
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        crud_window._discogs_id_box.setText(
            "https://www.discogs.com/release/990101-Anything"
        )
        crud_window._run_discogs_lookup()

        assert crud_window._selected_discogs_release_id() == "990101"
        assert not crud_window._discogs_tracks_group.isHidden()
        assert crud_window._discogs_suggest_group.isHidden()
        assert f"record #{record_id}" in crud_window._discogs_detail_label.text()
        assert crud_window._discogs_tracks_table.rowCount() == 1
        position_item = crud_window._discogs_tracks_table.item(0, 0)
        assert position_item is not None
        assert position_item.text() == "A1"
    finally:
        _drop_discogs_fixture(context, "990101", artist_id, record_id, song_id)


def test_discogs_lookup_resets_a_filter_that_would_hide_the_release(
    crud_window: MainWindow,
) -> None:
    context = crud_window.context
    artist_id, record_id, song_id = _make_discogs_fixture(
        context, "990102", "DiscogsTabFilter", linked=True
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        crud_window._discogs_filter.setCurrentIndex(2)  # not linked yet
        assert "990102" not in crud_window._discogs_releases

        crud_window._discogs_id_box.setText("990102")
        crud_window._run_discogs_lookup()

        assert crud_window._discogs_filter.currentIndex() == 0
        assert crud_window._selected_discogs_release_id() == "990102"
    finally:
        _drop_discogs_fixture(context, "990102", artist_id, record_id, song_id)


def test_discogs_unlinked_release_offers_suggestions_and_links(
    crud_window: MainWindow,
) -> None:
    context = crud_window.context
    artist_id, record_id, song_id = _make_discogs_fixture(
        context, "990103", "DiscogsTabMatch", linked=False
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        crud_window._discogs_filter.setCurrentIndex(2)  # not linked yet
        assert crud_window._select_discogs_release("990103")

        assert crud_window._discogs_tracks_group.isHidden()
        assert not crud_window._discogs_suggest_group.isHidden()
        record_item = crud_window._discogs_suggest_table.item(0, 1)
        assert record_item is not None
        assert record_item.text() == str(record_id)

        crud_window._discogs_suggest_table.selectRow(0)
        crud_window._link_selected_discogs_suggestion()

        assert "Linked release 990103" in crud_window._discogs_status.text()
        lookup = DiscogsService(context).lookup("990103")
        assert lookup is not None
        assert lookup.record is not None
        assert lookup.record["RecordID"] == record_id
        # The release left the "not linked yet" list.
        assert "990103" not in crud_window._discogs_releases
    finally:
        _drop_discogs_fixture(context, "990103", artist_id, record_id, song_id)


def test_discogs_link_without_a_selection_asks_for_one(
    window: MainWindow,
) -> None:
    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    window._link_selected_discogs_suggestion()

    assert "Select a suggested record" in window._discogs_status.text()


def test_discogs_double_click_opens_the_linked_record(
    crud_window: MainWindow,
) -> None:
    context = crud_window.context
    artist_id, record_id, song_id = _make_discogs_fixture(
        context, "990104", "DiscogsTabOpen", linked=True
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        assert crud_window._select_discogs_release("990104")
        row = crud_window._discogs_table.selectionModel().selectedRows()[0].row()

        crud_window._on_discogs_release_double_clicked(row, 0)

        assert crud_window.main_tabs.currentIndex() == 0
        assert crud_window.current_table == "Records"
        assert crud_window.current_row is not None
        assert crud_window.current_row["RecordID"] == record_id
    finally:
        _drop_discogs_fixture(context, "990104", artist_id, record_id, song_id)


def test_discogs_double_click_on_unlinked_release_stays_put(
    crud_window: MainWindow,
) -> None:
    context = crud_window.context
    artist_id, record_id, song_id = _make_discogs_fixture(
        context, "990105", "DiscogsTabStay", linked=False
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        assert crud_window._select_discogs_release("990105")
        row = crud_window._discogs_table.selectionModel().selectedRows()[0].row()

        crud_window._on_discogs_release_double_clicked(row, 0)

        assert crud_window.main_tabs.currentIndex() == DISCOGS_TAB_INDEX
        assert "no record yet" in crud_window._discogs_status.text()
    finally:
        _drop_discogs_fixture(context, "990105", artist_id, record_id, song_id)


def test_discogs_export_writes_the_visible_releases(
    window: MainWindow, tmp_path: Path
) -> None:
    window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    window._discogs_filter.setCurrentIndex(1)  # linked only
    export_path = tmp_path / "discogs.csv"

    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        window._export_table_widget(
            window._discogs_table, "discogs_releases.csv", "Discogs Releases"
        )

    with open(export_path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == window._discogs_table.rowCount()
    assert "Release ID" in rows[0]


# ============================================================
# Discogs import (Milestone 6B (2/N))
# ============================================================
#
# Both the file dialog and the Yes/No confirmation are patched, so
# nothing can wait for a click. Rows are created in the CRUD test
# database with release ids 9904xx and removed again.

IMPORT_HEADER = ["Artist", "Title", "release_id"]


def _write_discogs_csv(path: Path, rows: list[dict[str, str]]) -> Path:
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=IMPORT_HEADER)
        writer.writeheader()
        writer.writerows(rows)
    return path


def _add_plain_release(
    context: Any, release_id: str, artist: str, title: str
) -> None:
    repository_for(context, "Discogs").insert(
        {
            "ID": 990000 + int(release_id[2:]),
            "release_id": release_id,
            "Artist": artist,
            "Title": title,
        },
        commit=True,
    )


def _drop_plain_releases(context: Any, *release_ids: str) -> None:
    discogs = repository_for(context, "Discogs")
    for release_id in release_ids:
        discogs.delete(release_id, commit=True)


def test_discogs_import_adds_and_updates_after_confirmation(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    context = crud_window.context
    _add_plain_release(context, "990401", "Zzz Import", "Old Title")
    csv_path = _write_discogs_csv(
        tmp_path / "export.csv",
        [
            {"Artist": "Zzz Import", "Title": "New Title", "release_id": "990401"},
            {"Artist": "Zzz Fresh", "Title": "Brand New", "release_id": "990402"},
        ],
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        with patch(
            "PySide6.QtWidgets.QFileDialog.getOpenFileName",
            return_value=(str(csv_path), ""),
        ), patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as question:
            crud_window._import_discogs_export()

        summary = question.call_args[0][2]
        assert "1 new release(s) will be added" in summary
        assert "1 existing release(s) will be updated" in summary
        assert "Nothing is deleted" in summary

        assert "Imported: 1 new, 1 updated." in crud_window._discogs_status.text()
        discogs = repository_for(context, "Discogs")
        assert discogs.require("990401")["Title"] == "New Title"
        assert discogs.require("990402")["Title"] == "Brand New"
        assert "990402" in crud_window._discogs_releases  # list refreshed
    finally:
        _drop_plain_releases(context, "990401", "990402")


def test_discogs_import_declined_changes_nothing(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    context = crud_window.context
    _add_plain_release(context, "990403", "Zzz Import", "Old Title")
    csv_path = _write_discogs_csv(
        tmp_path / "export.csv",
        [{"Artist": "Zzz Import", "Title": "New Title", "release_id": "990403"}],
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        with patch(
            "PySide6.QtWidgets.QFileDialog.getOpenFileName",
            return_value=(str(csv_path), ""),
        ), patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            crud_window._import_discogs_export()

        assert crud_window._discogs_status.text() == "Import cancelled."
        title = repository_for(context, "Discogs").require("990403")["Title"]
        assert title == "Old Title"
    finally:
        _drop_plain_releases(context, "990403")


def test_discogs_import_cancelled_file_dialog_does_nothing(
    crud_window: MainWindow,
) -> None:
    crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    status_before = crud_window._discogs_status.text()

    with patch(
        "PySide6.QtWidgets.QFileDialog.getOpenFileName", return_value=("", "")
    ), patch("PySide6.QtWidgets.QMessageBox.question") as question:
        crud_window._import_discogs_export()

    question.assert_not_called()
    assert crud_window._discogs_status.text() == status_before


def test_discogs_import_rejects_a_file_that_is_not_a_discogs_export(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    bad = tmp_path / "other.csv"
    bad.write_text("Name,Age\nAnna,30\n", encoding="utf-8")

    crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
    with patch(
        "PySide6.QtWidgets.QFileDialog.getOpenFileName", return_value=(str(bad), "")
    ), patch("PySide6.QtWidgets.QMessageBox.question") as question:
        crud_window._import_discogs_export()

    question.assert_not_called()
    assert "Import failed" in crud_window._discogs_status.text()
    assert "release_id" in crud_window._discogs_status.text()


def test_discogs_import_up_to_date_file_needs_no_confirmation(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    context = crud_window.context
    _add_plain_release(context, "990404", "Zzz Same", "Same Title")
    csv_path = _write_discogs_csv(
        tmp_path / "export.csv",
        [{"Artist": "Zzz Same", "Title": "Same Title", "release_id": "990404"}],
    )

    try:
        crud_window.main_tabs.setCurrentIndex(DISCOGS_TAB_INDEX)
        with patch(
            "PySide6.QtWidgets.QFileDialog.getOpenFileName",
            return_value=(str(csv_path), ""),
        ), patch("PySide6.QtWidgets.QMessageBox.question") as question:
            crud_window._import_discogs_export()

        question.assert_not_called()
        assert "Nothing to import" in crud_window._discogs_status.text()
    finally:
        _drop_plain_releases(context, "990404")


# ============================================================
# Keyboard shortcuts (Milestone 6D (1/N))
# ============================================================
#
# Two styles of test. Tests using shown_window send REAL key presses
# to a shown, active window, which proves the key combinations
# themselves work. The others call a shortcut's activated signal,
# which is the same code path without needing window focus.

EXPECTED_SHORTCUTS = {
    "Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5",
    "Ctrl+F", "F5", "Ctrl+E", "Ctrl+N", "Ctrl+S", "Alt+Up", "Alt+Down",
    "Delete", "Ctrl+Z",
}


@pytest.fixture()
def shown_window(window: MainWindow) -> Iterator[MainWindow]:
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    try:
        yield window
    finally:
        window.hide()


def _press(window: MainWindow, key: str) -> None:
    """Send a real key press such as 'Ctrl+3' or 'F5' to the window."""

    *modifier_names, key_name = key.split("+")
    modifier_flags = {
        "Ctrl": Qt.KeyboardModifier.ControlModifier,
        "Alt": Qt.KeyboardModifier.AltModifier,
        "Shift": Qt.KeyboardModifier.ShiftModifier,
    }

    modifiers = Qt.KeyboardModifier.NoModifier
    for name in modifier_names:
        modifiers |= modifier_flags[name]

    QTest.keyClick(window, getattr(Qt.Key, f"Key_{key_name}"), modifiers)
    QApplication.processEvents()


def _trigger(window: MainWindow, key: str) -> None:
    window._shortcuts[key].activated.emit()


def test_all_expected_shortcuts_are_registered(window: MainWindow) -> None:
    assert set(window._shortcuts) == EXPECTED_SHORTCUTS

    for key, shortcut in window._shortcuts.items():
        assert isinstance(shortcut, QShortcut)
        assert shortcut.key() == QKeySequence(key)


def test_tabs_show_their_shortcut_as_a_tooltip(window: MainWindow) -> None:
    assert [
        window.main_tabs.tabToolTip(i) for i in range(window.main_tabs.count())
    ] == ["Ctrl+1", "Ctrl+2", "Ctrl+3", "Ctrl+4", "Ctrl+5"]


@pytest.mark.parametrize("number", [1, 2, 3, 4, 5])
def test_ctrl_number_switches_tab_with_a_real_key_press(
    shown_window: MainWindow, number: int
) -> None:
    other = 0 if number != 1 else 1
    shown_window.main_tabs.setCurrentIndex(other)

    _press(shown_window, f"Ctrl+{number}")

    assert shown_window.main_tabs.currentIndex() == number - 1


def test_ctrl_f_focuses_the_search_box_of_the_current_tab(
    shown_window: MainWindow,
) -> None:
    for tab_index, box_name in [
        (0, "search_box"),
        (3, "_global_search_box"),
        (4, "_discogs_id_box"),
    ]:
        shown_window.main_tabs.setCurrentIndex(tab_index)
        _press(shown_window, "Ctrl+F")

        assert getattr(shown_window, box_name).hasFocus(), box_name


def test_ctrl_f_on_the_dashboard_does_nothing(window: MainWindow) -> None:
    window.main_tabs.setCurrentIndex(1)

    with patch.object(window.search_box, "setFocus") as browse_focus:
        _trigger(window, "Ctrl+F")

    browse_focus.assert_not_called()


@pytest.mark.parametrize(
    ("tab_index", "method_name"),
    [
        (0, "refresh_database"),
        (1, "_refresh_dashboard"),
        (2, "_run_selected_report"),
        (3, "_run_global_search"),
        (4, "_refresh_discogs"),
    ],
)
def test_f5_refreshes_whatever_the_current_tab_shows(
    window: MainWindow, tab_index: int, method_name: str
) -> None:
    window.main_tabs.setCurrentIndex(tab_index)

    with patch.object(window, method_name) as refresh:
        _trigger(window, "F5")

    refresh.assert_called_once()


def test_ctrl_e_exports_the_rows_of_the_current_tab(
    window: MainWindow, tmp_path: Path
) -> None:
    window.load_table_data("Styles")
    export_path = tmp_path / "styles.csv"

    with patch(
        "PySide6.QtWidgets.QFileDialog.getSaveFileName",
        return_value=(str(export_path), ""),
    ):
        _trigger(window, "Ctrl+E")

    with open(export_path, newline="", encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == len(window.table_rows)


def test_ctrl_e_on_the_dashboard_has_nothing_to_export(
    window: MainWindow,
) -> None:
    window.main_tabs.setCurrentIndex(1)

    with patch("PySide6.QtWidgets.QFileDialog.getSaveFileName") as dialog:
        _trigger(window, "Ctrl+E")

    dialog.assert_not_called()


def test_ctrl_n_starts_a_new_record(window: MainWindow) -> None:
    window.load_table_data("Artists")
    window.table_widget.selectRow(0)
    assert window.current_row is not None

    _trigger(window, "Ctrl+N")

    assert window.current_row is None
    assert "New row ready" in window.message_label.text()


def test_ctrl_s_saves_the_record_being_edited(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzShortcutSave"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        row_idx = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ArtistID"] == artist_id
        )
        crud_window.table_widget.selectRow(row_idx)
        _set_form_field_text(crud_window, "Surname", "ZzzShortcutSaved")

        _trigger(crud_window, "Ctrl+S")

        assert artists.require(artist_id)["Surname"] == "ZzzShortcutSaved"
    finally:
        artists.delete(artist_id, commit=True)


@pytest.mark.parametrize("key", ["Ctrl+S", "Ctrl+N"])
def test_save_and_new_do_nothing_outside_the_browse_tab(
    window: MainWindow, key: str
) -> None:
    window.main_tabs.setCurrentIndex(2)  # Reports

    with patch.object(window.save_button, "click") as save, patch.object(
        window.new_button, "click"
    ) as new:
        _trigger(window, key)

    save.assert_not_called()
    new.assert_not_called()


def test_alt_down_and_alt_up_move_the_selected_schedule_row(
    crud_window: MainWindow,
) -> None:
    programs_repo = repository_for(crud_window.context, "Programs")
    songs = repository_for(crud_window.context, "Songs")
    song_a, song_b = songs.all(limit=2)
    program_id = programs_repo.insert(
        {"ProgName": "ShortcutMoveUITest"}, commit=True
    )
    program_service = ProgramService(crud_window.context)
    program_service.add_song(program_id, 1.0, song_id=song_a["SongID"])
    program_service.add_song(program_id, 2.0, song_id=song_b["SongID"])

    def positions() -> dict[int, float]:
        return {
            entry["SongID"]: entry["Position"]
            for entry in program_service.schedule_for_program(program_id)
        }

    try:
        table_widget = _schedule_table_widget(crud_window, program_id)
        table_widget.selectRow(0)  # song_a at position 1

        _trigger(crud_window, "Alt+Down")

        assert positions() == {song_a["SongID"]: 2.0, song_b["SongID"]: 1.0}

        # The selection followed the moved row, so Alt+Up undoes it
        # without selecting anything again.
        _trigger(crud_window, "Alt+Up")

        assert positions() == {song_a["SongID"]: 1.0, song_b["SongID"]: 2.0}
    finally:
        for entry in program_service.schedule_for_program(program_id):
            program_service.remove_song(program_id, entry["Position"])
        programs_repo.delete(program_id, commit=True)


def test_alt_arrows_do_nothing_when_the_tab_has_no_move_buttons(
    window: MainWindow,
) -> None:
    window.load_table_data("Artists")
    window.table_widget.selectRow(0)

    _trigger(window, "Alt+Up")  # must simply do nothing
    _trigger(window, "Alt+Down")

    assert window.main_tabs.currentIndex() == 0


# ============================================================
# Delete with confirmation, and the Delete key (Milestone 6D (2/N))
# ============================================================


def _artist_row(window: MainWindow, artist_id: int) -> int:
    return next(
        r
        for r in range(len(window.table_rows))
        if window.table_rows[r]["ArtistID"] == artist_id
    )


def test_delete_key_only_works_while_the_record_list_has_focus(
    window: MainWindow,
) -> None:
    shortcut = window._shortcuts["Delete"]

    assert shortcut.context() == Qt.ShortcutContext.WidgetShortcut
    assert shortcut.parent() is window.table_widget


def test_declining_the_confirmation_keeps_the_record(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzDeleteDeclined"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            crud_window.delete_button.click()

        assert artists.get(artist_id) is not None
        assert crud_window.message_label.text() == "Delete cancelled."
    finally:
        artists.delete(artist_id, commit=True)


def test_confirmation_names_the_record_being_deleted(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert(
        {"Surname": "ZzzDeleteNamed", "Name": " "}, commit=True
    )

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as question:
            crud_window.delete_record()

        text = question.call_args[0][2]
        assert f"Artists #{artist_id} (ZzzDeleteNamed)" in text
        assert "bring it back with Undo delete" in text
        # The safe answer is the default.
        assert question.call_args[0][4] == QMessageBox.StandardButton.No
    finally:
        artists.delete(artist_id, commit=True)


def test_delete_key_on_the_record_list_deletes_after_confirming(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzDeleteKey"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.show()
        crud_window.activateWindow()
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        crud_window.table_widget.setFocus()
        QApplication.processEvents()

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as question:
            QTest.keyClick(crud_window.table_widget, Qt.Key.Key_Delete)
            QApplication.processEvents()

        question.assert_called_once()
        assert artists.get(artist_id) is None
    finally:
        crud_window.hide()
        artists.delete(artist_id, commit=True)


def test_delete_key_in_a_text_box_does_not_delete_the_record(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzDeleteTyping"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.show()
        crud_window.activateWindow()
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        crud_window.search_box.setFocus()
        QApplication.processEvents()

        with patch("PySide6.QtWidgets.QMessageBox.question") as question:
            QTest.keyClick(crud_window.search_box, Qt.Key.Key_Delete)
            QApplication.processEvents()

        question.assert_not_called()
        assert artists.get(artist_id) is not None
    finally:
        crud_window.hide()
        artists.delete(artist_id, commit=True)


# ============================================================
# Cover artwork (Milestone 7A (2/N))
# ============================================================


def _picture(directory: Path, name: str = "cover.png", size=(300, 200)) -> Path:
    path = directory / name
    Image.new("RGB", size, (30, 90, 200)).save(path)
    return path


def _new_record(context: Any, title: str) -> int:
    return RecordService(context).create(title=title)


def _select_record(window: MainWindow, record_id: int) -> None:
    window.load_table_data("Records")
    row = next(
        r
        for r in range(len(window.table_rows))
        if window.table_rows[r]["RecordID"] == record_id
    )
    window.table_widget.selectRow(row)


def test_cover_panel_shows_only_for_a_selected_record(
    window: MainWindow,
) -> None:
    _select_table_via_combo(window, "Records")
    assert not window.cover_group.isHidden()

    window.start_new_record()  # nothing saved yet, so no ID to attach to
    assert window.cover_group.isHidden()

    _select_table_via_combo(window, "Artists")
    assert window.cover_group.isHidden()


def test_choosing_an_image_sets_and_shows_the_cover(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverChoose")

    try:
        _select_record(crud_window, record_id)
        assert not crud_window.cover_remove_button.isEnabled()
        assert ArtworkService().get(record_id) is None

        with patch(
            "PySide6.QtWidgets.QFileDialog.getOpenFileName",
            return_value=(str(_picture(tmp_path)), ""),
        ):
            crud_window.cover_choose_button.click()

        stored = ArtworkService().get(record_id)
        assert stored is not None
        pixmap = crud_window.cover_label.pixmap()
        assert not pixmap.isNull()
        assert pixmap.width() <= crud_window.cover_label.width()
        assert crud_window.cover_remove_button.isEnabled()
        assert crud_window.message_label.text() == "Cover updated."
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_cancelling_the_file_dialog_changes_nothing(
    crud_window: MainWindow,
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverCancel")

    try:
        _select_record(crud_window, record_id)

        with patch("PySide6.QtWidgets.QFileDialog.getOpenFileName", return_value=("", "")):
            crud_window.cover_choose_button.click()

        assert ArtworkService().get(record_id) is None
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_a_file_that_is_not_an_image_is_reported_not_stored(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverBad")
    bad = tmp_path / "notes.txt"
    bad.write_text("not a picture", encoding="utf-8")

    try:
        _select_record(crud_window, record_id)

        with patch(
            "PySide6.QtWidgets.QFileDialog.getOpenFileName", return_value=(str(bad), "")
        ), patch("PySide6.QtWidgets.QMessageBox.warning") as warning:
            crud_window.cover_choose_button.click()

        warning.assert_not_called()  # reported in the status line instead
        assert "Cover not changed" in crud_window.message_label.text()
        assert "notes.txt" in crud_window.message_label.text()
        assert ArtworkService().get(record_id) is None
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_removing_the_cover_asks_first(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverRemove")
    ArtworkService().set_image(record_id, _picture(tmp_path))

    try:
        _select_record(crud_window, record_id)
        assert crud_window.cover_remove_button.isEnabled()

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as question:
            crud_window.cover_remove_button.click()

        assert ArtworkService().get(record_id) is not None
        text = question.call_args[0][2]
        assert f"Records #{record_id} (ZzzCoverRemove)" in text
        assert question.call_args[0][4] == QMessageBox.StandardButton.No

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            crud_window.cover_remove_button.click()

        assert ArtworkService().get(record_id) is None
        assert crud_window.message_label.text() == "Cover removed."
        assert not crud_window.cover_remove_button.isEnabled()
        assert crud_window.cover_label.pixmap().isNull()
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_the_panel_follows_the_selected_record(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    with_cover = _new_record(crud_window.context, "ZzzCoverHas")
    without_cover = _new_record(crud_window.context, "ZzzCoverHasNot")
    ArtworkService().set_image(with_cover, _picture(tmp_path))

    try:
        _select_record(crud_window, with_cover)
        assert not crud_window.cover_label.pixmap().isNull()

        _select_record(crud_window, without_cover)
        assert crud_window.cover_label.pixmap().isNull()
        assert "No cover" in crud_window.cover_label.text()
    finally:
        RecordService(crud_window.context).delete(with_cover)
        RecordService(crud_window.context).delete(without_cover)


def _drop_event(mime: QMimeData) -> QDropEvent:
    return QDropEvent(
        QPointF(10, 10),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def test_dropping_an_image_file_on_the_cover_sets_it(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverDrop")
    picture = _picture(tmp_path, "dropped.png")

    try:
        _select_record(crud_window, record_id)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(picture))])
        event = _drop_event(mime)
        crud_window.cover_label.dropEvent(event)

        assert event.isAccepted()
        assert ArtworkService().get(record_id) is not None
        assert not crud_window.cover_label.pixmap().isNull()
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_dropping_something_that_is_not_a_file_is_ignored(
    crud_window: MainWindow,
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverDropText")

    try:
        _select_record(crud_window, record_id)

        mime = QMimeData()
        mime.setText("just some text")
        event = _drop_event(mime)
        event.accept()
        crud_window.cover_label.dropEvent(event)

        assert not event.isAccepted()
        assert ArtworkService().get(record_id) is None
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_only_file_drags_are_welcomed_over_the_cover(
    window: MainWindow, tmp_path: Path
) -> None:
    # A stand-in event: Qt's own QDragEnterEvent constructor is
    # deprecated in this PySide6 release, and all this checks is what
    # the label does with the event it is handed.
    def enter(mime: QMimeData) -> tuple[bool, bool]:
        event = MagicMock()
        event.mimeData.return_value = mime
        window.cover_label.dragEnterEvent(event)
        return event.acceptProposedAction.called, event.ignore.called

    files = QMimeData()
    files.setUrls([QUrl.fromLocalFile(str(_picture(tmp_path)))])
    text = QMimeData()
    text.setText("hello")
    web = QMimeData()
    web.setUrls([QUrl("https://example.com/cover.png")])

    assert enter(files) == (True, False)
    assert enter(text) == (False, True)
    assert enter(web) == (False, True)  # only files on this computer


def test_deleting_a_record_deletes_its_cover(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzCoverDelete")
    ArtworkService().set_image(record_id, _picture(tmp_path))

    _select_record(crud_window, record_id)

    with patch(
        "PySide6.QtWidgets.QMessageBox.question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        crud_window.delete_button.click()

    assert ArtworkService().get(record_id) is None


def test_deleting_a_row_of_another_table_leaves_covers_alone(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzCoverArtist"}, commit=True)
    # A cover filed under the same number as the artist, belonging to
    # whichever record has that ID: deleting the ARTIST must not touch it.
    ArtworkService().set_image(artist_id, _picture(tmp_path))

    try:
        crud_window.load_table_data("Artists")
        row = next(
            r
            for r in range(len(crud_window.table_rows))
            if crud_window.table_rows[r]["ArtistID"] == artist_id
        )
        crud_window.table_widget.selectRow(row)

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            crud_window.delete_button.click()

        assert artists.get(artist_id) is None
        assert ArtworkService().get(artist_id) is not None
    finally:
        artists.delete(artist_id, commit=True)


# ============================================================
# Undo delete (Milestone 7B (2/N))
# ============================================================


def _delete_selected(window: MainWindow) -> None:
    with patch(
        "PySide6.QtWidgets.QMessageBox.question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        window.delete_button.click()


def test_undo_is_unavailable_until_something_is_deleted(
    window: MainWindow,
) -> None:
    assert not window.undo_button.isEnabled()
    assert window.undo_button.toolTip() == "Nothing to undo"


def test_ctrl_z_is_bound_to_the_record_list_only(window: MainWindow) -> None:
    shortcut = window._shortcuts["Ctrl+Z"]

    assert shortcut.context() == Qt.ShortcutContext.WidgetShortcut
    assert shortcut.parent() is window.table_widget


def test_undo_brings_back_the_deleted_record_and_selects_it(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert(
        {"Surname": "ZzzUndoWindow", "Name": "Alex"}, commit=True
    )

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        _delete_selected(crud_window)

        assert artists.get(artist_id) is None
        assert crud_window.undo_button.isEnabled()
        assert f"Artists #{artist_id} (Alex)" in crud_window.undo_button.toolTip()
        assert "Press Undo delete" in crud_window.message_label.text()

        crud_window.undo_button.click()

        assert artists.require(artist_id)["Surname"] == "ZzzUndoWindow"
        assert not crud_window.undo_button.isEnabled()
        assert crud_window.message_label.text() == (
            f"Restored Artists #{artist_id} (Alex)."
        )
        assert crud_window.current_row is not None
        assert crud_window.current_row["ArtistID"] == artist_id
    finally:
        artists.delete(artist_id, commit=True)


def test_declining_the_delete_leaves_nothing_to_undo(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzUndoDeclined"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))

        with patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            crud_window.delete_button.click()

        assert not crud_window.undo_button.isEnabled()
    finally:
        artists.delete(artist_id, commit=True)


def test_undo_also_brings_back_the_cover(
    crud_window: MainWindow, tmp_path: Path
) -> None:
    record_id = _new_record(crud_window.context, "ZzzUndoWindowCover")
    ArtworkService().set_image(record_id, _picture(tmp_path))

    try:
        _select_record(crud_window, record_id)
        _delete_selected(crud_window)
        assert ArtworkService().get(record_id) is None

        crud_window.undo_button.click()

        assert ArtworkService().get(record_id) is not None
        assert not crud_window.cover_label.pixmap().isNull()
    finally:
        RecordService(crud_window.context).delete(record_id)


def test_undo_shows_the_record_even_after_switching_tables(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzUndoSwitch"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        _delete_selected(crud_window)

        _select_table_via_combo(crud_window, "Songs")
        assert crud_window.current_table == "Songs"

        crud_window.undo_button.click()

        assert crud_window.current_table == "Artists"
        assert crud_window.current_row is not None
        assert crud_window.current_row["ArtistID"] == artist_id
    finally:
        artists.delete(artist_id, commit=True)


def test_undo_reports_when_the_id_has_been_taken(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzUndoGone"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        _delete_selected(crud_window)
        artists.insert(
            {"ArtistID": artist_id, "Surname": "ZzzUndoNewcomer"}, commit=True
        )

        crud_window.undo_button.click()

        assert crud_window.message_label.text().startswith("Cannot undo:")
        assert artists.require(artist_id)["Surname"] == "ZzzUndoNewcomer"
    finally:
        artists.delete(artist_id, commit=True)


def test_only_the_latest_deletion_can_be_undone(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    first = artists.insert({"Surname": "ZzzUndoOne", "Name": "One"}, commit=True)
    second = artists.insert({"Surname": "ZzzUndoTwo", "Name": "Two"}, commit=True)

    try:
        for artist_id in (first, second):
            crud_window.load_table_data("Artists")
            crud_window.table_widget.selectRow(
                _artist_row(crud_window, artist_id)
            )
            _delete_selected(crud_window)

        assert f"Artists #{second} (Two)" in crud_window.undo_button.toolTip()

        crud_window.undo_button.click()

        assert artists.get(second) is not None
        assert artists.get(first) is None
        assert not crud_window.undo_button.isEnabled()
    finally:
        artists.delete(second, commit=True)


def test_ctrl_z_on_the_record_list_undoes_the_delete(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzUndoKey"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        _delete_selected(crud_window)
        assert artists.get(artist_id) is None

        crud_window.show()
        crud_window.activateWindow()
        crud_window.table_widget.setFocus()
        QApplication.processEvents()
        QTest.keyClick(
            crud_window.table_widget,
            Qt.Key.Key_Z,
            Qt.KeyboardModifier.ControlModifier,
        )
        QApplication.processEvents()

        assert artists.get(artist_id) is not None
    finally:
        crud_window.hide()
        artists.delete(artist_id, commit=True)


def test_ctrl_z_while_typing_is_left_to_the_text_box(
    crud_window: MainWindow,
) -> None:
    artists = repository_for(crud_window.context, "Artists")
    artist_id = artists.insert({"Surname": "ZzzUndoTyping"}, commit=True)

    try:
        crud_window.load_table_data("Artists")
        crud_window.table_widget.selectRow(_artist_row(crud_window, artist_id))
        _delete_selected(crud_window)

        crud_window.show()
        crud_window.activateWindow()
        crud_window.search_box.setFocus()
        QApplication.processEvents()
        QTest.keyClick(
            crud_window.search_box,
            Qt.Key.Key_Z,
            Qt.KeyboardModifier.ControlModifier,
        )
        QApplication.processEvents()

        # Ctrl+Z in a text box undoes typing, not the deletion.
        assert artists.get(artist_id) is None
        assert crud_window.undo_button.isEnabled()
    finally:
        crud_window.hide()
        crud_window.undo_button.click()  # put it back so cleanup is uniform
        artists.delete(artist_id, commit=True)


# ============================================================
# Remembered window and theme (Milestone 9A (2/N))
# ============================================================
#
# settings.json is redirected for every test here (isolated_settings),
# and the system look is restored afterwards, so nothing leaks.


def _window_with_settings(**values: Any) -> MainWindow:
    Settings().update(values)
    return MainWindow()


def test_a_first_run_opens_at_the_default_size_and_table(
    qapp: QApplication,
) -> None:
    window = MainWindow()

    assert (window.width(), window.height()) == (
        config.WINDOW_WIDTH,
        config.WINDOW_HEIGHT,
    )
    assert window.current_table == "Artists"
    assert not window.isMaximized()


def test_a_saved_size_is_restored(qapp: QApplication) -> None:
    window = _window_with_settings(window_width=1111, window_height=777)

    assert (window.width(), window.height()) == (1111, 777)


def test_a_saved_position_on_screen_is_restored(qapp: QApplication) -> None:
    window = _window_with_settings(window_x=20, window_y=30)

    assert (window.x(), window.y()) == (20, 30)


def test_a_position_outside_every_screen_is_ignored(
    qapp: QApplication,
) -> None:
    # e.g. saved on a second monitor that is no longer connected
    window = _window_with_settings(window_x=15000, window_y=15000)

    assert (window.x(), window.y()) != (15000, 15000)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("window_width", "wide"),
        ("window_width", True),
        ("window_width", 50),
        ("window_width", 1600.5),
        ("window_width", None),
        ("window_height", -4),
        ("window_height", 99999),
    ],
)
def test_unusable_saved_sizes_are_ignored(
    qapp: QApplication, key: str, value: Any
) -> None:
    window = _window_with_settings(**{key: value})

    assert (window.width(), window.height()) == (
        config.WINDOW_WIDTH,
        config.WINDOW_HEIGHT,
    )


def test_a_saved_maximised_state_is_restored(qapp: QApplication) -> None:
    assert _window_with_settings(maximized=True).isMaximized()


def test_only_a_real_true_counts_as_maximised(qapp: QApplication) -> None:
    assert not _window_with_settings(maximized="yes").isMaximized()


def test_the_last_table_is_opened_again(qapp: QApplication) -> None:
    window = _window_with_settings(last_table="Songs")

    assert window.current_table == "Songs"
    # the combo box shows what is loaded, not just the first entry
    assert window.table_combo.currentText() == "Songs"
    assert window.table_widget.rowCount() > 0


@pytest.mark.parametrize("table", ["Nonsense", "Discogs", 7, None])
def test_an_unknown_last_table_is_ignored(
    qapp: QApplication, table: Any
) -> None:
    window = _window_with_settings(last_table=table)

    assert window.current_table == "Artists"


def test_the_state_is_saved(window: MainWindow) -> None:
    window.resize(900, 650)
    window.move(40, 50)
    _select_table_via_combo(window, "Records")

    window._save_window_state()

    saved = Settings()
    assert saved.get("window_width") == 900
    assert saved.get("window_height") == 650
    assert (saved.get("window_x"), saved.get("window_y")) == (40, 50)
    assert saved.get("maximized") is False
    assert saved.get("last_table") == "Records"


def test_closing_the_window_saves_its_state(window: MainWindow) -> None:
    window.resize(950, 640)
    _select_table_via_combo(window, "Styles")

    # closeEvent also disconnects the shared database, which other
    # tests still need.
    with patch.object(window.db, "connected", False):
        window.closeEvent(QCloseEvent())

    saved = Settings()
    assert saved.get("window_width") == 950
    assert saved.get("last_table") == "Styles"


def test_what_was_saved_comes_back_next_time(qapp: QApplication) -> None:
    first = MainWindow()
    first.resize(1000, 700)
    _select_table_via_combo(first, "Songs")
    first._save_window_state()

    second = MainWindow()

    assert (second.width(), second.height()) == (1000, 700)
    assert second.current_table == "Songs"


# ---------------------------------------------------------------
# Theme
# ---------------------------------------------------------------


def _theme_menu_actions(window: MainWindow) -> list[QAction]:
    view_menu = window.menuBar().actions()[0].menu()
    assert isinstance(view_menu, QMenu)
    theme_menu = view_menu.actions()[0].menu()
    assert isinstance(theme_menu, QMenu)
    return theme_menu.actions()


def test_the_view_menu_offers_the_three_looks(window: MainWindow) -> None:
    actions = _theme_menu_actions(window)

    assert [a.text() for a in actions] == ["System default", "Light", "Dark"]
    assert all(a.isCheckable() for a in actions)
    assert [a.isChecked() for a in actions] == [True, False, False]


def test_the_system_look_is_the_default(qapp: QApplication) -> None:
    MainWindow()

    assert current_theme() == "system"
    assert qapp.styleSheet() == ""


def test_a_saved_theme_is_applied_at_startup(qapp: QApplication) -> None:
    window = _window_with_settings(theme="dark")

    assert current_theme() == "dark"
    assert qapp.styleSheet() != ""
    assert window._theme_actions["dark"].isChecked()


def test_choosing_a_theme_applies_and_remembers_it(
    window: MainWindow, qapp: QApplication
) -> None:
    window._theme_actions["dark"].trigger()
    assert current_theme() == "dark"
    assert qapp.styleSheet() != ""
    assert Settings().get("theme") == "dark"

    window._theme_actions["light"].trigger()
    assert current_theme() == "light"
    assert Settings().get("theme") == "light"

    window._theme_actions["system"].trigger()
    assert current_theme() == "system"
    assert qapp.styleSheet() == ""
    assert Settings().get("theme") == "system"


def test_an_unknown_saved_theme_means_the_system_look(
    qapp: QApplication,
) -> None:
    window = _window_with_settings(theme="purple")

    assert current_theme() == "system"
    assert window._theme_actions["system"].isChecked()


def test_a_theme_that_fails_is_reported_and_not_saved(
    window: MainWindow,
) -> None:
    with patch("ui.window_state.apply_theme", side_effect=ThemeError("boom")):
        window._theme_actions["dark"].trigger()

    assert "Theme not applied: boom." in window.message_label.text()
    assert Settings().get("theme") == "system"
    assert window._theme_actions["system"].isChecked()


def test_a_theme_that_fails_at_startup_keeps_the_saved_choice(
    qapp: QApplication,
) -> None:
    Settings().set("theme", "dark")

    with patch("ui.window_state.apply_theme", side_effect=ThemeError("not installed")):
        window = MainWindow()

    # The window still opens, in the system look, and the choice is kept
    # for when the problem is fixed.
    assert window._theme_actions["system"].isChecked()
    assert Settings().get("theme") == "dark"


def test_the_window_does_not_creep_across_save_and_restore(
    qapp: QApplication,
) -> None:
    """
    move() positions the window's frame (title bar and borders
    included) but geometry() is the area inside it. Saving one and
    restoring with the other shifts the window by the frame's width
    every time the application is opened.
    """

    window = MainWindow()
    window.show()
    window.move(30, 40)
    QApplication.processEvents()

    for _ in range(3):
        window._save_window_state()
        window.hide()
        window = MainWindow()
        window.show()
        QApplication.processEvents()

    frame = window.frameGeometry()
    assert (frame.x(), frame.y()) == (30, 40)


def test_a_maximised_window_remembers_where_and_how_big_it_returns_to(
    qapp: QApplication,
) -> None:
    window = MainWindow()
    window.resize(900, 650)
    window.show()
    window.move(40, 50)
    QApplication.processEvents()

    window.showMaximized()
    QApplication.processEvents()
    assert window.isMaximized()

    window._save_window_state()
    window.hide()

    saved = Settings()
    assert saved.get("maximized") is True
    # the size and position it will have when restored, not the full screen
    assert (saved.get("window_width"), saved.get("window_height")) == (900, 650)
    assert (saved.get("window_x"), saved.get("window_y")) == (40, 50)


def test_form_fields_get_their_text_colour_back_after_a_theme(
    window: MainWindow,
) -> None:
    """The visible bug: after Dark then System default, the fields of the
    record form kept the theme's pale-blue text colour."""

    _select_table_via_combo(window, "Records")
    title = window.form_fields["Title"]
    role = QPalette.ColorRole.Text
    original = title.palette().color(role)

    window._theme_actions["dark"].trigger()
    window._theme_actions["light"].trigger()
    window._theme_actions["system"].trigger()

    assert title.palette().color(role) == original


# ============================================================
# Keyboard polish (Milestone 9C)
# ============================================================


def _help_menu_action(window: MainWindow) -> QAction:
    menu = window.menuBar().actions()[1].menu()
    assert isinstance(menu, QMenu)
    return menu.actions()[0]


def test_the_help_lists_exactly_the_shortcuts_that_exist(
    window: MainWindow,
) -> None:
    """One list feeds the Help window; if a shortcut is added or removed
    and the list is not, this fails."""

    listed = {key for _label, keys, _text in SHORTCUT_HELP for key in keys}

    assert listed == set(window._shortcuts) | {"Esc", "F1"}


def test_the_help_menu_shows_the_shortcut_list(window: MainWindow) -> None:
    action = _help_menu_action(window)
    assert action.text() == "&Keyboard Shortcuts"
    assert action.shortcut() == QKeySequence("F1")

    action.trigger()

    dialog = window._shortcut_help_dialog
    assert dialog is not None and dialog.isVisible()
    table = dialog.findChild(QTableWidget)
    assert table is not None
    assert table.rowCount() == len(SHORTCUT_HELP)
    shown = [
        (table.item(r, 0).text(), table.item(r, 1).text())  # type: ignore[union-attr]
        for r in range(table.rowCount())
    ]
    assert shown == [(label, text) for label, _keys, text in SHORTCUT_HELP]
    dialog.close()


def test_asking_for_help_twice_reuses_the_window(window: MainWindow) -> None:
    action = _help_menu_action(window)

    action.trigger()
    first = window._shortcut_help_dialog
    action.trigger()

    assert window._shortcut_help_dialog is first
    assert first is not None
    first.close()


def test_f1_opens_the_shortcut_list(shown_window: MainWindow) -> None:
    _press(shown_window, "F1")

    dialog = shown_window._shortcut_help_dialog
    assert dialog is not None and dialog.isVisible()
    dialog.close()


@pytest.mark.parametrize(
    ("tab", "box"),
    [(0, "search_box"), (3, "_global_search_box"), (4, "_discogs_id_box")],
)
def test_esc_clears_the_box_you_are_typing_in(
    shown_window: MainWindow, tab: int, box: str
) -> None:
    line = getattr(shown_window, box)
    shown_window.main_tabs.setCurrentIndex(tab)
    line.setText("something")
    line.setFocus()
    QApplication.processEvents()

    QTest.keyClick(line, Qt.Key.Key_Escape)

    assert line.text() == ""


def test_clearing_the_filter_with_esc_shows_every_row_again(
    shown_window: MainWindow,
) -> None:
    window = shown_window
    window.load_table_data("Artists")
    total = window.table_widget.rowCount()
    window.search_box.setFocus()
    window.search_box.setText("zzzzzz-no-such-artist")
    assert any(window.table_widget.isRowHidden(r) for r in range(total))

    QTest.keyClick(window.search_box, Qt.Key.Key_Escape)

    assert not any(window.table_widget.isRowHidden(r) for r in range(total))


def test_esc_is_left_alone_when_there_is_nothing_to_clear(
    window: MainWindow,
) -> None:
    escape = window._escape_filters[0]
    box = window.search_box

    def key_event(key: Qt.Key, modifiers: Qt.KeyboardModifier) -> QKeyEvent:
        return QKeyEvent(QEvent.Type.KeyPress, key, modifiers)

    esc = key_event(Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)

    box.setText("")
    assert escape.eventFilter(box, esc) is False  # passes through

    box.setText("abc")
    assert escape.eventFilter(box, key_event(Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier)) is False
    assert escape.eventFilter(box, key_event(Qt.Key.Key_Escape, Qt.KeyboardModifier.ShiftModifier)) is False
    assert box.text() == "abc"

    assert escape.eventFilter(box, esc) is True
    assert box.text() == ""


def test_the_last_tab_is_opened_again(qapp: QApplication) -> None:
    assert _window_with_settings(last_tab=3).main_tabs.currentIndex() == 3


@pytest.mark.parametrize("value", [-1, 99, "Search", 1.5, True, None])
def test_an_unusable_saved_tab_is_ignored(
    qapp: QApplication, value: Any
) -> None:
    assert _window_with_settings(last_tab=value).main_tabs.currentIndex() == 0


def test_a_first_run_opens_on_the_browse_tab(qapp: QApplication) -> None:
    assert MainWindow().main_tabs.currentIndex() == 0


def test_the_tab_is_saved_and_comes_back(qapp: QApplication) -> None:
    first = MainWindow()
    first.main_tabs.setCurrentIndex(2)
    first._save_window_state()
    assert Settings().get("last_tab") == 2

    assert MainWindow().main_tabs.currentIndex() == 2


@pytest.mark.parametrize("theme_name", ["system", "light", "dark"])
def test_every_row_of_the_shortcut_list_is_visible_in_every_look(
    window: MainWindow, theme_name: str
) -> None:
    """The themes have taller rows; a fixed window height once hid the
    last entries behind a scroll bar in the dark theme."""

    window._theme_actions[theme_name].trigger()
    window._show_shortcut_help()
    QApplication.processEvents()

    dialog = window._shortcut_help_dialog
    assert dialog is not None
    table = dialog.findChild(QTableWidget)
    assert table is not None

    assert table.verticalScrollBar().maximum() == 0
    dialog.close()


# ============================================================
# The form pane is named after the table (Milestone 10B)
# ============================================================


@pytest.mark.parametrize(
    "table", ["Artists", "Songs", "Records", "Programs", "Styles"]
)
def test_the_form_pane_is_named_after_the_table(
    window: MainWindow, table: str
) -> None:
    _select_table_via_combo(window, table)

    assert window.form_group.title() == f"{table} record details"


def test_the_form_pane_has_the_first_tables_name_at_startup(
    window: MainWindow,
) -> None:
    assert window.current_table == "Artists"
    assert window.form_group.title() == "Artists record details"


def test_the_form_pane_title_follows_every_change_of_table(
    window: MainWindow,
) -> None:
    for table in ("Songs", "Programs", "Songs", "Styles", "Artists"):
        _select_table_via_combo(window, table)
        assert window.form_group.title() == f"{table} record details"


def test_the_form_pane_title_follows_a_jump_to_a_linked_record(
    window: MainWindow,
) -> None:
    """Double-clicking a linked value opens the other table's record."""

    _select_table_via_combo(window, "Records")
    window._navigate_to_related_value("Artists", "ArtistID", "1")

    assert window.current_table == "Artists"
    assert window.form_group.title() == "Artists record details"
