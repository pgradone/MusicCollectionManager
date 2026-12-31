# MusicCollectionManager — Developer Manual

## 1. Purpose

MusicCollectionManager is a Python application built around a SQLite database. Its architecture separates database access, schema metadata, generic repository operations, relationship operations, service-layer behavior, and the user interface.

The central objective is to keep application code independent from table-specific SQL wherever practical.

The developer manual places particular emphasis on the database architecture, the responsibilities of DatabaseManager, SchemaManager, DatabaseContext, Repository, relationship_operations, the service layer, and the intended UI → services → database flow

## 2. Architectural Overview

```text
main.py / Application
        │
        ▼
       UI
        │
        ▼
    Services
        │
        ▼
Repository / Relationship Operations
        │
        ▼
  DatabaseContext
     /       \
    ▼         ▼
DatabaseManager  SchemaManager
    │
    ▼
  SQLite
```

The SQLite connection is owned by `DatabaseManager`. Higher layers should not independently create SQLite connections.

## 3. Database Layer — `core/database.py`

`DatabaseManager` is the low-level database gateway. It handles:

- opening and closing SQLite connections
- SQL execution
- parameter handling
- transactions
- commits and rollbacks
- query logging/timing
- database information
- integrity checks
- low-level schema access

It is the intended sole owner of the SQLite connection.

## 4. Schema Layer — `core/schema.py`

`SchemaManager` sits above `DatabaseManager` and discovers/caches metadata such as:

- tables
- columns
- primary keys
- foreign keys
- indexes
- table relationships

This lets the repository layer understand a table without hard-coding its structure everywhere.

## 5. Database Context — `core/context.py`

`DatabaseContext` coordinates `DatabaseManager` and `SchemaManager`.

It exposes:

```python
context.database
context.schema
```

Its lifecycle is:

1. connect the database
2. optionally load schema metadata
3. expose initialized components
4. clear schema state and disconnect when closed

It does not replace either manager.

## 6. Generic Repository — `core/repository.py`

`Repository` provides metadata-aware CRUD for a table:

- `all`
- `find`
- `get`
- `require`
- `count`
- `insert`
- `update`
- `delete`
- `exists`

It is instantiated with a `DatabaseContext` and table name and obtains structure through `SchemaManager`.

The repository handles normal and composite primary keys.

## 7. Composite Keys

Examples include:

```text
Belong   : SongID + StyleID
Contain  : RecordID + SongID
Sing     : ArtistID + SongID
```

Generic code must not assume every record is identified by one integer.

## 8. Relationship Operations — `core/relationship_operations.py`

The relationship layer provides generic operations such as:

```text
list_related
link
unlink
reorder
```

The current junction-table relationships include:

```text
Sing
Contain
Belong
```

The objective is to describe a relationship once and operate generically rather than implementing table-specific relationship code.

## 9. Direct and Reverse-Direct Relationships

`direct` and `reverse_direct` relationships have different key semantics from junction tables.

The project uses these shapes for relationships such as:

```text
Records ↔ Artist
Programs ↔ Schedule
```

They should therefore not be forced into the junction-table implementation.

## 10. Relationship Descriptions

Relationship metadata contains the information required for generic operations. A significant addition is `source_table`, which allows an operation to validate the owning/source row without requiring the caller to supply the table name repeatedly.

Conceptually:

```text
Relationship
    ├── source table
    ├── target table
    ├── relationship type
    └── key/column mapping
```

This makes relationship behavior declarative rather than table-specific.

## 11. Services Layer

The `services/` layer contains application-facing behavior. It builds on the generic infrastructure below it (repositories and relationship operations) rather than duplicating SQL or connection management.

| Module | Role |
| --- | --- |
| `artist_service.py`, `song_service.py`, `record_service.py`, `program_service.py` | Business operations for one entity, such as creating a record, linking a Discogs release, or moving schedule lines. |
| `report_service.py` | Dashboard statistics and the integrity reports. |
| `search_service.py` | Global search across the main tables. |
| `discogs_service.py` | Reaching records and songs through a Discogs release number, and suggesting matches. |
| `discogs_import.py` | Importing a newer Discogs collection export. |
| `artwork_service.py` | Cover image files for Records. |
| `delete_undo.py` | Deleting a row from a main table in a way that can be undone. |

The entity services validate input and raise service-specific errors (`ServiceError` subclasses). Report, search and Discogs services are different in kind: they read whole tables rather than perform single-row operations, so they use `repository_for()` directly. None of them contains SQL.

`ProgramService` owns the schedule, because `Schedule` does not fit the generic relationship model: its primary key includes `Position`, it carries copied BPM and year values, and `SongID` is only a soft foreign key. `move_selected()` moves any set of lines (adjacent or not) by one place, computed from one snapshot of the schedule and written in a single transaction.

Utilities that need no `DatabaseContext` live in `core/`: `export.py` (file writers), `backup.py`, `logger.py` and `settings.py`. `settings.py` stores the window state and the theme (see Settings, Window State and Themes).

## 12. Reporting, Search and Discogs

These services are read-only, apart from `DiscogsService.confirm_match()` which delegates to `RecordService.link_discogs()`.

### `ReportService`
`dashboard_stats()` returns a frozen `DashboardStats` dataclass: counts per table, average BPM, collection value (valuation of records without a sold date) and sold value, missing-metadata counts, and recently created programs. "Recently added" exists only for `Programs`, because `Programs.DateCreate` is the only creation timestamp in the schema.

The integrity reports are `songs_without_artists`, `songs_without_records`, `artists_without_songs`, `records_without_songs`, `duplicate_artists` and `songs_sung_by_many_artists`. They were chosen from the saved queries of the legacy `Musi.accdb`. `duplicate_artists` groups by case-insensitive, trimmed `(Surname, Name)`; it never groups rows with no surname, and it deliberately does not group by surname alone, since unrelated people share common surnames.

### `SearchService`
`search(query)` is a case-insensitive substring search over Artists (name, surname), Songs (title), Records (title), Programs (name, description) and Styles (label). A blank query returns nothing. Each hit is a `SearchResult(table, primary_key_column, primary_key_value, row)`, which is what lets the UI navigate to it.

### `DiscogsService`
- `parse_release_id(text)` accepts `98675`, `r98675`, `[r98675]` or a discogs.com release URL and returns the digits as text, because `Discogs.release_id` is a text key.
- `lookup(text)` returns a `DiscogsLookup(release, record, artist, tracks)`. Tracks come from `Contain`, ordered by their free-text `Position`.
- `list_releases(linked=...)` adds the linked record's id and title (`RecordID`, `RecordTitle`) to each release.
- `suggest_records(release_id)` scores unlinked records against a release using `difflib`. Artist and title are normalised (case, punctuation, a leading "the", and Discogs' `(5)` disambiguation suffix) and compared both combined and as titles alone, because record titles in this collection often start with the artist. Records that already hold a release are skipped. Checked against the existing 81 links: the right record was first in 76 and in the top three in 79. It takes about 0.2 s per release, and is only run for the release being looked at.
- `confirm_match()` links through `RecordService.link_discogs()`. The database enforces that a release belongs to at most one record (a unique column), and that is not duplicated in code.

The service works only on data already in the database; it never calls discogs.com.

## 13. Export and Import

### Export: `core/export.py`
`export_to_csv`, `export_to_excel` and `export_to_pdf` each take `(rows, columns, path)`, where rows are dicts and columns give the order. They are stateless and know nothing about the database. Excel output has a bold header, content-sized columns and a sheet title cleaned for Excel's rules (no `\ / ? * [ ] :`, at most 31 characters). The PDF is landscape with a repeating header row, and columns share the page width equally so even the 12-column Records table fits.

### Export in the UI
`MainWindow._export_table_widget()` is shared by Browse, Reports, Search and Discogs. It reads **from the `QTableWidget`**, not from the Python data that built it: only visible rows, in their current visual order, under the current headers. This is deliberate. `filter_rows()` hides rows with `setRowHidden()` without touching `table_rows`, and a header click reorders the widget without touching it either, so exporting `table_rows` would silently ignore both. The format follows the extension typed in the save dialog.

### Import: `services/discogs_import.py`
`DiscogsImporter` brings a Discogs collection export (CSV) into the `Discogs` table.

- `read_export(path)` parses the file (BOM-safe), turns blank cells into `NULL`, ignores unknown columns, skips rows with a missing, non-numeric or duplicate `release_id` and reports them as problems. A file without a `release_id` column raises `DiscogsImportError`.
- `preview(path)` returns an `ImportPreview` (new rows, changes with old and new values, unchanged count, count of database releases absent from the file, problems) without changing anything. Only the columns present in the file are compared.
- `apply(preview)` writes everything inside one `database.transaction()`, so a failure part-way rolls back completely. New rows get `ID` = highest `ID` + 1 and `https://www.discogs.com/release/<id>` as their link.

Rules that must be kept: **nothing is deleted** (a release missing from the file may be linked to a record), `release_id` is never changed, and `Records` is never touched, so existing `Records.Discogs_release` links stay valid.

## 14. Artwork

Records can have a cover image. It is deliberately **not** stored in the database: there is no artwork column or table, so the feature changed nothing in `Musi.db` and needed no migration.

### `services/artwork_service.py`
`ArtworkService(folder=None)` works only with files (like `core/export.py` and `core/backup.py`, it has no `DatabaseContext`). The folder defaults to `config.ARTWORK_FOLDER`, read when the object is created so a test can redirect it.

- A cover is `artwork/<RecordID>.jpg`. `path_for()` says where it would be, `get()` returns the path only if the file exists.
- `set_image(record_id, source)` opens the source with Pillow, turns it upright using its EXIF orientation, flattens transparency onto white, shrinks it to fit within `MAX_SIZE` (1000) pixels without enlarging, and saves a JPEG. It writes `<id>.jpg.tmp` first and then `os.replace`s it, so a failure never destroys the cover already there.
- Anything unreadable raises `ArtworkError` with a message naming the file; a missing file, a non-image and a decompression bomb all take that path.
- `remove(record_id)` returns whether there was a cover.
- `read(record_id)` returns the stored bytes and `write_raw(record_id, data)` puts the same bytes back unchanged; they exist so a deleted record's cover can be restored. Every failure to read or write a file, including failing to create the folder, surfaces as `ArtworkError`, never a raw `OSError`, because the window only expects the former.

### The Cover panel in `main.py`
`cover_group` sits beside the record details and is visible only while a `Records` row with an integer ID is selected (`_current_record_id()`). `_update_cover_panel()` runs at the start of `_update_related_tabs()` (which `load_table_data()` always ends with) and at the end of `clear_form()`, so it follows every selection change. It loads the picture from the file's bytes instead of `QPixmap(path)`, so a replaced cover is never served from Qt's cache.

`ArtworkLabel` is a `QLabel` that accepts a dropped image file and emits `imageDropped(path)`; it welcomes only local files, not text or web addresses. Problems with a chosen file are shown in the status line, not in a message box.

### Deleting records
`DeleteUndo.delete()` (see Undoing a Deletion) removes the cover of a deleted **Records** row, after keeping its bytes so an undo can restore it. This matters because SQLite can hand a deleted record's ID to a later record, which would otherwise inherit the old cover. The cleanup is in `DeleteUndo`, not in `RecordService.delete()`, so tests of `RecordService` never touch the artwork folder. Rows of other tables are never touched, even if their ID equals a record's ID.

### Not covered by backups
`backup_database()` copies only the database. Covers live in `artwork/`, which is not backed up and is in `.gitignore`.

## 15. Undoing a Deletion

`services/delete_undo.py` makes the **Delete** action in Browse undoable, in the cheapest way that is also safe.

### Why a plain re-insert is enough
Every foreign key in the database is `NO ACTION`, and `DatabaseManager` turns `PRAGMA foreign_keys` on. A row that other rows still reference therefore **cannot be deleted at all**; the database refuses and nothing changes. So a deletion that succeeds removes exactly one row (plus a Record's cover file), and inserting that same row again, primary key included, restores everything. Undeclared "soft" references (`Records.ArtistID`, `Schedule.SongID`) point at the right row again by themselves. If the schema ever gains `ON DELETE CASCADE`, this assumption breaks and the undo must also capture the cascaded rows. `tests/test_schema_assumptions.py` checks it against the real and the test database, so such a change fails the tests with an explanation.

### `DeleteUndo(context, artwork=None)`
- `delete(table, key)` reads the row (`require`), reads the cover bytes for `Records`, deletes the row, then deletes the cover file, and remembers a `DeletedRecord(table, primary_key_column, row, cover)`. Nothing is remembered and nothing is lost if the database refuses. A cover that cannot be read abandons the deletion before anything is removed.
- `restore()` re-inserts the stored row, writes the cover back, and returns `RestoreResult(record, cover_restored)`. `cover_restored` is `None` (no cover), `True`, or `False` (the row is back but the cover could not be written; logged).
- `last` is the deletion `restore()` would undo.

Deliberate limits: **one level** (a new deletion replaces the remembered one), **in memory** (gone when the application closes), and a restore is **refused with `UndoError`** if the primary key has been taken since, which can happen because SQLite may reuse a deleted row's ID. After a refusal the deletion stays remembered.

### In the window
`MainWindow` owns one `DeleteUndo` (`self._deletions`), and `delete_record()` calls it instead of the repository. The **Undo delete** button (`undo_button`) is enabled only while something can be restored, and its tooltip names the record. `_undo_delete()` reloads the table when the restored row belongs to the table already showing, because `_navigate_to_related_value()` only reloads when the table combo changes, and then selects the restored row. `Ctrl+Z` is bound to the record list only (`WidgetShortcut`), so Ctrl+Z in a text box keeps undoing typing.

## 16. Startup, Backup and Logging

`main.run_startup_tasks()` runs first in `main()`, before the `QApplication` and `MainWindow` exist:

1. `initialise_logger()` configures the root logger: a rotating file `logs/music_collection.log` plus the console, at `config.LOG_LEVEL`. (`logging.basicConfig` is not used as well, because that would print every console line twice.)
2. If `config.AUTO_BACKUP` is on and `todays_backup()` finds a file named `Musi_<today>_*.db`, nothing more is done. This gives one backup a day, so `MAX_BACKUPS` (30) covers thirty days rather than thirty launches.
3. Otherwise `backup_database()` copies the database to `backups/Musi_<YYYYMMDD>_<HHMMSS>.db`, prunes the oldest beyond `MAX_BACKUPS`, and returns the new path (or `None` when disabled or there is no database yet).

A failed backup (`OSError`) is logged as a warning and never stops the application starting.

**Why a plain file copy is safe:** the database uses the default `delete` journal mode, and the copy is taken before the application opens a connection. If the database were ever switched to WAL mode, replace the copy with SQLite's online backup API (`sqlite3.Connection.backup`).

Only the database is backed up; cover images in `artwork/` are not (see Artwork).

Backups are named by date, and `todays_backup()` reads the date from the name rather than the file's modified time, which a copy or restore can change. `backups/` and `logs/` are in `.gitignore`.

Configuration lives in `config.py`: `AUTO_BACKUP`, `MAX_BACKUPS`, `BACKUP_FOLDER`, `LOG_FOLDER`, `LOG_LEVEL`, `EXPORT_FOLDER`, `DATABASE_FILE`.

## 17. Settings, Window State and Themes

### `core/settings.py`
`Settings` reads and writes `config.SETTINGS_FILE` (`settings.json`). Keys: `theme`, `window_width`, `window_height`, `window_x`, `window_y`, `maximized`, `last_table`, `last_tab`. `get()`, `set()` (writes at once) and `update()` (several values, one write).

Settings must never stop the application starting or closing, so:
- a file that cannot be read, or is not a JSON object, is renamed to `settings.json.bad` (kept, not destroyed) and the defaults are used;
- a file that cannot be written is logged and ignored; the values still work for the session;
- a file that loads is trusted as it is, without merging in defaults, so every consumer must validate what it reads.

### Window state (`MainWindow`)
- `_restore_window_geometry()` runs right after the default `resize()`. `_saved_int()` accepts only real in-range integers (a `bool` is not one), so a hand-edited or damaged value is ignored rather than crashing or producing a tiny window. `_is_reachable()` rejects a saved position that is not on any connected screen. `maximized` counts only when it is exactly `True`.
- `_restore_last_tab()` runs after `_restore_last_table()` and reopens the main tab that was showing (an integer in range, validated like the sizes; setting the tab loads its data through the normal tab-change path).
- `_restore_last_table()` runs **after** the first `refresh_database()` and selects the table through the combo box. Setting `current_table` alone would load the table but leave the combo box on the first entry (see the combo-box note under Testing).
- `_save_window_state()` runs first in `closeEvent`. It stores the **frame** position (`frameGeometry().topLeft()`), because `move()` takes the frame's corner, and the inner size. Saving `geometry()` instead drifts the window by the frame's width at every start. For a maximised window it works back to where the frame will be after restoring (`normalGeometry()` minus the frame offset). A test opens and closes the window three times to guard against drift.

### Themes (`theme.py`)
`THEMES` maps `system`, `light` and `dark` to qt-material theme files (`None` means "leave the look alone"). `apply_theme(app, name)`:
- qt-material sets the application style to Fusion **and** installs a stylesheet, so returning to `system` clears the stylesheet *and* restores the original style, remembered before the first change;
- an unknown name means `system`; a missing package or any failure raises `ThemeError` after restoring the system look, because a cosmetic problem must not stop the application;
- `DENSITY_SCALE = "-2"` keeps lists such as a Schedule tall enough to use; the library's default spacing is generous.
- returning to `system` must undo everything the theme changed, and clearing the stylesheet does not: qt-material also changes a colour in the **application palette**, and Qt does not restore each **widget's palette** when a stylesheet is removed, so every label, field, header and scroll bar kept the theme's accent colour as its text (a pale blue). `_restore_system_look()` therefore clears the stylesheet, restores the original style, resets the application palette, and resets the palette of every widget (the application sets no palette of its own, so an empty one is correct). A window-level test (`test_form_fields_get_their_text_colour_back_after_a_theme`) guards it; a lone top-level widget does *not* show the problem, so test with children inside a window.

`MainWindow._build_menu()` builds **View > Theme** (a checkable, exclusive action group) and applies the saved theme without rewriting it. `_set_theme()` applies a choice and saves it; if applying fails it reports the problem, shows the system look, and does **not** overwrite the saved choice, so the theme returns once the package is installed. After every change the columns of all tables are re-measured, since type and spacing changed.

### Testing notes
- `tests/test_main_window.py` has an autouse fixture, `isolated_settings`, that points `config.SETTINGS_FILE` at a throwaway file so tests never touch the real one.
- Its teardown also puts the system look back **and deletes the windows the test created**. Applying a stylesheet restyles every live widget, so leftover windows made the theme tests take over a minute.
- Do not call `MainWindow.closeEvent` in a test without patching `window.db.connected` to `False`; it disconnects the shared database.

## 18. Code Layout: main.py and ui/

The window is one class, `MainWindow`, built from mixins. Each mixin is a module in `ui/` and owns one area of the window; `main.py` holds what belongs to the window as a whole. The split moved code without rewriting it: every one of the original 89 `MainWindow` methods is character-for-character identical in its new home, and the window renders pixel-for-pixel the same as before.

| Module | Class | Owns |
| --- | --- | --- |
| `main.py` | `MainWindow` | `__init__` (builds the window), `refresh_database`, `load_table_data`, `closeEvent`; `run_startup_tasks()` and `main()` |
| `ui/browse.py` | `BrowseMixin` | the record list, the form, save, delete, undo, filtering, navigation between records |
| `ui/related.py` | `RelatedMixin` | the tabs under the form: related records and junction tables |
| `ui/schedule.py` | `ScheduleMixin` | a program's Schedule, and the programs that schedule a song |
| `ui/dashboard.py`, `ui/reports.py`, `ui/search.py`, `ui/discogs.py` | one mixin each | the Dashboard, Reports, Search and Discogs tabs (reports also hold `REPORT_DEFINITIONS`) |
| `ui/cover.py` | `CoverMixin`, `ArtworkLabel` | the cover panel of a record |
| `ui/window_state.py` | `WindowStateMixin` | remembering the window, the View > Theme menu |
| `ui/shortcuts.py` | `ShortcutsMixin` | keyboard shortcuts |
| `ui/export.py` | `ExportMixin` | exporting a table |
| `ui/common.py` | | `MAIN_TABLES`, `SOFT_FOREIGN_KEYS`, `TableItem` and a sort-key helper |
| `ui/base.py` | `WindowBase` | declarations only, see below |

### Why `ui/base.py` exists
A mixin uses attributes created in `MainWindow.__init__` or in another mixin, and calls methods that live in other mixins. `WindowBase` (a `QMainWindow` subclass that every mixin derives from) declares all of those, so each file type-checks on its own and Pylance can follow them. It has two parts:
- the instance attributes, with their types;
- the methods one mixin calls on another, as stubs inside `if TYPE_CHECKING:`, so they exist for the type checker only and can never silently stand in for a real method at run time.

**When you add a method** that another mixin or `MainWindow` will call, add a matching stub (same signature) to the `TYPE_CHECKING` block in `ui/base.py`. **When you add an attribute** set in one place and used in another, declare it there too. Pyright tells you when either is missing.

### Rules that follow from the split
- `main.py` re-exports the names other code imports from it (`__all__`: `MainWindow`, `main`, `run_startup_tasks`, `MAIN_TABLES`, `SOFT_FOREIGN_KEYS`, `REPORT_DEFINITIONS`, ...).
- A test cannot patch a name in `main` to affect code that now lives in `ui/`. Patch the real object instead: `PySide6.QtWidgets.QMessageBox.question`, `PySide6.QtWidgets.QFileDialog.getSaveFileName`, or the module that uses the name (`ui.window_state.apply_theme`).
- The mixins do not import `main` (that would be circular); they import `ui.base` and `ui.common`.

## 19. UI Layer

The preferred dependency direction is:

```text
UI
 ↓
Services
 ↓
Repository / Relationship Operations
 ↓
DatabaseContext
 ↓
DatabaseManager + SchemaManager
 ↓
SQLite
```

UI code should not independently open SQLite connections or duplicate repository SQL.

### The tabs
`MainWindow` has five top-level tabs in a `QTabWidget`: Browse, Dashboard, Reports, Search and Discogs. Each tab's widget is kept (`_browse_widget`, `_dashboard_widget`, `_reports_widget`, `_search_widget`, `_discogs_widget`) so code can tell which is showing. Dashboard, Reports and Discogs load their data the first time they are opened, via `_on_main_tab_changed`. The new tabs report problems in a status label rather than a `QMessageBox`, because a modal box waits for a click.

Navigation from any tab to a record goes through `_navigate_to_related_value()`, which switches back to Browse, selects the table in the combo box and selects the row.

### Relationship-driven subforms
The tabs under the record form come from `discover_relationships()`, not from hard-coded lists. Whether a junction table's extra column is a number or free text is read from the declared column type: `Relationship.numeric_extra_columns` lists the numeric ones, and only those get Move Up / Move Down / Renumber controls. `Contain.Position` is text (`A1`, `B2`), so it is edited directly in the cell instead. `Relationship.order_column` marks an ordered child table such as `Schedule`, whose primary key is the foreign key plus one numeric column.

### Reloading and the schedule selection
`load_table_data()` rebuilds the related tabs **more than once per call**, because re-selecting the current row fires the selection signal again. Anything a rebuild must restore therefore has to be idempotent and cleared only after the whole reload has finished. `_pending_schedule_reselect` follows this rule: it is set before the reload, re-applied by every rebuild of the Schedule tab, and cleared afterwards, which is what keeps the moved rows selected.

### Keyboard shortcuts
`_install_shortcuts()` creates the `QShortcut` objects, keeps them in `self._shortcuts` keyed by their key text, and sets tooltips. Handlers do not duplicate behavior: they click the same button the mouse would (`save_button`, `new_button`, each tab's export button, and the Move Up / Move Down buttons of the open related tab). `Delete` is bound to the record list only (`Qt.ShortcutContext.WidgetShortcut` with `table_widget` as parent); a window-wide Delete would fire while erasing text in a box. `delete_record()` itself asks for confirmation, so the button and the key behave identically. `Ctrl+Z` is bound the same way (record list only) and presses `undo_button`.

**Esc** is not a `QShortcut`. `EscapeClearsText` (in `ui/shortcuts.py`) is an event filter installed on the three search/lookup boxes; it empties a box that has text and lets Esc through untouched otherwise, so Esc still cancels a cell edit or closes a dialog. A shortcut was avoided because Esc is the universal "cancel" key. **Help > Keyboard Shortcuts (F1)** is a `QAction` in `_build_menu()` that opens a small non-modal window built from `SHORTCUT_HELP`, a list of `(label, keys, description)` rows in `ui/shortcuts.py`. That list is the single source for the help; `test_the_help_lists_exactly_the_shortcuts_that_exist` compares its keys with `self._shortcuts` plus Esc and F1, so adding or removing a shortcut without updating the list fails the tests. The help table sizes itself to its rows (`AdjustToContents`) because row height depends on the theme; a fixed height once hid the last rows in the dark theme.

## 20. Why the Layers Matter

| Layer | Responsibility |
|---|---|
| UI | Presentation and user interaction |
| Services | Application/business behavior |
| Relationship operations | Generic relationship behavior |
| Repository | Generic table CRUD and validation |
| DatabaseContext | Lifecycle and coordination |
| SchemaManager | Database metadata |
| DatabaseManager | SQLite access and transactions |
| SQLite | Persistent data |

This separation allows one layer to evolve without rewriting the entire application.

## 21. Transaction Semantics

Transaction control remains with `DatabaseManager`.

Repository operations can request commit behavior, but the repository does not own the SQLite connection.

The distinction is:

```text
Repository:
    what database operation is performed

DatabaseManager:
    how the SQLite transaction is controlled
```

The transaction tests cover insert/update/delete with both commit and rollback behavior.

## 22. Portability to Other Databases

The application runs on **SQLite** (the default) and **PostgreSQL** (see PostgreSQL Backend). This section records where database-specific code lives, what a further backend has to provide, and which assumptions about the data and schema the code makes. The points marked *checked* are enforced by tests.

### Where database-specific code lives
Everything above the database layer, meaning every service, the window, export, import, artwork and undo, contains **no SQL**.

| Place | What is database-specific |
| --- | --- |
| `core/database.py` | `BaseDatabaseManager` (the contract, see below, and what every backend shares: one instance per backend, the transaction wrapper, query timing, schema helpers derived from `columns()` and `foreign_keys()`) and `DatabaseManager`, the SQLite backend. The only module that imports `sqlite3`: connecting, `PRAGMA foreign_keys`, `BEGIN`, schema introspection with `PRAGMA`, `sqlite_master`, rows as `sqlite3.Row`. |
| `core/postgres.py` | `PostgresDatabaseManager`, the PostgreSQL backend. The only module that imports `psycopg`. |
| `core/dialect.py` | `SqlDialect` says how a database spells what differs in the SQL the repository writes: value placeholders, identifier quoting, `LIMIT` / `OFFSET`, how a new row's key is learned (`RETURNING`), and how a text column is sorted. `SqliteDialect` and `PostgresDialect` are the only places those are written. Each manager declares its dialect. |
| `core/backend.py` | `create_database_manager()`: the one place that knows which backends exist; reads `config.DATABASE_BACKEND`. psycopg is imported only when PostgreSQL is chosen. |
| `core/repository.py` | Builds all the SQL statements, but takes placeholders, quoting, paging, `RETURNING` and sort keys from `self.dialect`. The statements themselves are plain `SELECT`, `INSERT`, `UPDATE`, `DELETE` and `COUNT(*)`. |
| `core/schema.py`, `core/relationships.py` | Built from what the manager reports. The vocabulary is SQLite's: type names such as `INTEGER`, rule names such as `NO ACTION`. `_has_numeric_affinity()` recognises numeric types by name fragments, and the form picks its widgets the same way (`date`, `int`, `real`). A backend translates its own type names into this vocabulary. |
| `core/backup.py` | Copies the SQLite database file. Skipped for other backends (see `run_startup_tasks`). |

### The contract: `BaseDatabaseManager`
A backend is a subclass that provides these abstract methods, and the class cannot be created without them: `connect`, `disconnect`, `commit`, `rollback`, `begin`, `execute` (returns a cursor), `executemany`, `tables`, `columns`, `foreign_keys`, `indexes`, `table_exists`, `count`, `exists`, `integrity_check`, the `last_insert_id` property, and a `dialect`. Rows from `fetchone` / `fetchall` and the schema methods must be indexable by column name; problems are reported as `QueryError` / `ConnectionError`. The schema methods return rows shaped like SQLite's `PRAGMA` output (`columns`: cid, name, type, notnull, dflt_value, pk; `foreign_keys`: id, seq, table, from, to, on_update, on_delete, match; `indexes`: seq, name, unique, origin, partial). `integrity_check()` returns `"ok"` when the database is sound; what "sound" means is the backend's own.

### Adding another backend (for example Oracle)
Use `core/postgres.py` as the template.
1. Subclass `BaseDatabaseManager`: connect from a connection string, run SQL, read that database's catalog for `tables` / `columns` / `foreign_keys` / `indexes`, and translate its errors. Report column types in the application's vocabulary, and give dates and times to the application as text.
2. Write a `SqlDialect`: the placeholder (numbered styles such as Oracle's `:1` are supported; the repository passes each placeholder's position), identifier quoting, paging (Oracle: `OFFSET m ROWS FETCH NEXT n ROWS ONLY`), `returning_clause`, and `order_expression` if text would otherwise sort by locale.
3. Add it to `core/backend.py` and its driver to a requirements file.
4. Give it a way to copy the data in (`tools/migrate_to_postgres.py` is the model) and its own backup method.
5. Run the whole suite on it through the harness (see PostgreSQL Backend, Testing). That run, not the reading of the code, is what proves a backend works.

### Assumptions to review for another database
- **Dates are text to the application.** `Programs.DateCreate` and similar columns reach the code as text such as `2002-06-30 09:05:26`. The Discogs importer decides what changed by comparing `str(stored value)` with the file's text. PostgreSQL stores real `timestamp` columns but hands them over as text (a loader in `core/postgres.py`); a backend that returned `datetime` objects would make every Discogs row look changed.
- **Generated keys.** A single integer key fills itself in. SQLite may give a deleted row's number to a later row; PostgreSQL never does. Undo delete re-inserts a row under its original key, so the key column must accept explicit values (`GENERATED BY DEFAULT`, not `ALWAYS`); the code refuses an undo when the key has been taken.
- **Foreign keys never cascade** (*checked* by `tests/test_schema_assumptions.py`, against both the real and the test database). Undo delete depends on it: a row that others depend on cannot be deleted, so a successful delete removes exactly one row. The same test checks that each main table has a single-column primary key.
- **Row order is not a given.** SQL promises no order without `ORDER BY`, and when sorting by a title or surname it promises nothing about rows that tie. SQLite gave insertion order by accident and PostgreSQL gives physical order, which changes after an update. The repository therefore always adds the primary key as a last sort key (*checked*), and sorts text by bytes on PostgreSQL (`COLLATE "C"`), because many PostgreSQL servers sort by language rules ("apple" before "Banana") and SQLite compares bytes.
- **Oracle details.** Quoted identifiers are case-sensitive; an empty string is the same as `NULL`; and columns such as `Catalog#` and `Collection Media Condition` must stay quoted. Identifiers are already always quoted.
- **Whole-table reads.** The report, search and Discogs services read whole tables with `Repository.all()` and work in Python. That is fine for thousands of rows and would need database-side filtering for very large tables.

### What is not about the database
The services and the window are about *music*: table names, `MAIN_TABLES`, `SOFT_FOREIGN_KEYS`, `REPORT_DEFINITIONS`, the Discogs tab. A different collection (for example videos) would replace `services/` and those lists and keep `core/`. That follows the design choice of a generic engine with domain services on top.

## 23. PostgreSQL Backend

### Choosing it
Two environment variables, so nothing about it (and no password) is kept in a file: `MCM_DATABASE_BACKEND=postgres` and `MCM_POSTGRES_DSN=postgresql://user:password@host:5432/dbname`. Without the first, the application uses SQLite exactly as before. The driver is optional (`pip install -r requirements-postgres.txt`); `core/backend.py` imports it only when PostgreSQL is chosen and says what to install if it is missing.

### `core/postgres.py`
- **Vocabulary.** The catalog's types are reported as the application's: `bigint` and `integer` as `INTEGER`, `double precision` as `REAL`, `timestamp` as `DATETIME`, `text` as `TEXT`. This matters: the form chooses a date picker or a number box from words in the type name.
- **Dates as text.** A loader registered on the connection hands `timestamp`, `timestamptz` and `date` values over as the text PostgreSQL sends, as SQLite always did.
- **Errors.** psycopg errors become `QueryError`. PostgreSQL refuses every statement after an error until a rollback, SQLite does not, so outside an explicit `transaction()` block the manager rolls back itself and the connection stays usable. Inside a block the block rolls back.
- **Keys.** There is no session-wide "last row id" (`last_insert_id` is `None`). `Repository.insert` appends `RETURNING "key"` for a single-column key (`SqlDialect.returning_clause`) and returns what the database says, including for an explicit key (undo). A table with no single key returns `None`.
- **Schema.** `columns`, `foreign_keys` and `indexes` read `information_schema` and `pg_catalog` and return rows shaped like SQLite's `PRAGMA` output. `integrity_check()` confirms every table can be read and no declared foreign key has an orphaned row.
- **Safety.** `database_path` describes the connection without its password; the window and logs use it, never the connection string. Automatic backup is skipped (it copies the SQLite file, which is not the data in use); back the database up with `pg_dump`.
- **Placeholders.** `%s`. The repository writes no literal `%`.

### Ordering
See "Row order is not a given" above. `Repository._order_sql()` is the one place ORDER BY is built. It was introduced after comparing the two databases cell by cell showed the Discogs list in a different order: releases by the same artist had been coming back in insertion order, which is an accident of how the legacy data was imported. The order among equal titles or surnames is now the key order, on both databases.

### Known differences a user can see
- Whole numbers in decimal columns show with a decimal point (`Val2026` `4` as `4.0`); SQLite stored them as integers. A date stored without a time (`2000-01-01`) shows as midnight.
- Deleted keys are not reused.
- Database error messages differ in wording.

### `tools/migrate_to_postgres.py`
`python -m tools.migrate_to_postgres --sqlite Musi.db --dsn ...` copies a SQLite file into PostgreSQL. It opens the SQLite file read-only (a test checks the file is byte-identical afterwards), creates the tables, copies the rows, then adds indexes, resets each identity sequence to the highest key, and adds the foreign keys. Types: `INTEGER` to `bigint` (a single integer key becomes `GENERATED BY DEFAULT AS IDENTITY`), `TEXT` to `text`, `REAL` and `NUMERIC` to `double precision` (so Python still gets floats, not `Decimal`), `DATETIME` to `timestamp`.

SQLite is loosely typed, so values are converted where that is unambiguous (`'12'` in an integer column) and set to `NULL` where not, and a row whose key or required column would be empty is skipped. Everything is listed in the report; a whole number widened to a decimal is not counted, as it loses nothing. A foreign key whose existing rows have no parent is added `NOT VALID` (checked for new data only) and reported. Exit code: 0 complete, 1 finished with adjustments, 2 refused (for example tables already exist; use `--drop`).

### Testing
`MCM_TEST_BACKEND=postgres python -m pytest -q` runs the **same suite** on PostgreSQL. `tests/conftest.py` gets a PostgreSQL server (see below), migrates the production and test databases into it, and installs a manager that accepts the SQLite file paths the tests assign (`database.database = TEST_DATABASE`) and uses the PostgreSQL copy of that file. Tests that are about SQLite itself carry `@pytest.mark.sqlite_only` and are skipped there. `test_the_suite_runs_on_the_backend_it_was_asked_for` fails if a run quietly used the wrong database.

Backend-specific tests, which run in either mode and skip when `psycopg` or a PostgreSQL server is unavailable: `tests/test_postgres_backend.py` (the schema seen the same way on both, keys, errors, transactions, integrity) and `tests/test_migration.py` (a real copy, untidy data, conversions, the command line). Shared fixtures: `pg_server`, `pg_dsn`, `pg_run`.

**Which PostgreSQL the tests use.** Either of two, and without one the PostgreSQL tests are skipped (the SQLite tests are unaffected):
- a throwaway server from `pgserver`: `pip install -r requirements-pgserver.txt`. It is a separate, opt-in file because it is not published for every platform and Python version (it could not be installed on one Windows machine), and an optional helper must never make `pip install -r requirements-dev.txt` fail;
- a server you already have: set `MCM_TEST_POSTGRES_ADMIN_DSN` to a connection string for a user allowed to create databases, for example in PowerShell `$env:MCM_TEST_POSTGRES_ADMIN_DSN = "postgresql://postgres:password@localhost:5432/postgres"`. If it is set but unusable the tests **error with the reason** instead of skipping, so a typo cannot make them quietly disappear.

On an existing server the tests create databases named `mcm_test_...` and drop them afterwards (`DROP DATABASE ... WITH (FORCE)`; the helpers refuse any name without that prefix, and a leftover from an interrupted run is replaced). Use a development server, not one whose data matters.

Not covered: a PostgreSQL server that sorts by language rules (the test server has only the byte-order collation; the `COLLATE "C"` clause is tested as text and for its result on a byte-order server), PostgreSQL versions other than the one `pgserver` ships (16), Windows, SSL, and connection loss.

## 24. Reading the Data from Microsoft Access

Access is used as a **viewer** of the SQLite data, not as a database the application runs on. Nothing in the application changes: Access links to the SQLite file through the SQLite ODBC driver. (An Access *backend* was considered and not chosen; its main obstacles would be that Access SQL has no `OFFSET` and no `RETURNING`, that `TOP n` goes after `SELECT` and takes a literal, and that text sorts ignoring case and accents with no way to override it.)

### `tools/snapshot_for_access.py`
`python -m tools.snapshot_for_access` writes a read-only copy (default `exports/Musi_for_Access.db`) for Access to link to. It exists so that Access never touches the real file: Access's writes through ODBC would not pass the checks the application makes, and a second program on the same SQLite file invites "database is locked".
- The original is opened `mode=ro` and read with SQLite's backup API, so the copy is consistent even while the application has the file open, and holds only committed data.
- The copy is built in a temporary file, checked (`PRAGMA integrity_check`, and the same row count for every table), and only then moved into place, so a failure leaves the previous copy intact.
- It is set to `journal_mode = DELETE`: a file in WAL mode cannot be opened read-only.
- It is marked read-only with the operating system's attribute (`--writable` leaves it editable). A refresh clears the attribute on the old copy first; if Access has the file open the replace fails and the message says to close Access.
- **Every connection is closed explicitly** (`contextlib.closing`). `with sqlite3.connect(...)` only commits and leaves the connection open. Windows will not replace or delete a file that anything still has open (SQLite opens files without allowing it), so the first version of this tool left a handle on the finished copy and every *refresh* failed with "Access is denied" on Windows, while Linux, which allows replacing an open file, never showed it. Two tests guard this on Linux: one looks for a handle left on the copy (`/proc/self/fd`), one imitates Windows by refusing to replace an open file.

### What was checked, and what was not
Checked with the same SQLite ODBC driver family on Linux (unixODBC and `libsqliteodbc`, through pyodbc) against the real database: all 11 tables are visible, every primary key (including the composite keys of `Sing`, `Belong`, `Contain` and `Schedule`) and all 8 foreign keys are reported, no column is reported as a 64-bit integer (the usual cause of `#Deleted` in Access), `TEXT` columns are reported as long text, and all 2,169 values in the four `DATETIME` columns are read as real dates. A read of the read-only copy through the driver and a three-table join also worked.

**Not checked:** Access itself (its linking dialog, how it displays the columns, the 32/64-bit driver match). That requires Windows and Access. The user manual's steps follow Access's documented menus and have not been run from here.

## 25. Foreign Keys and Integrity

SQLite foreign-key enforcement is part of the tested architecture.

Relationships such as `Belong`, `Contain`, and `Sing` must not create references to nonexistent parent records.

Database integrity checks are also part of the test coverage.

All foreign keys are `NO ACTION`: nothing cascades, and a row that other rows depend on cannot be deleted. Undo delete relies on this, and `tests/test_schema_assumptions.py` checks it (see Portability to Other Databases).

## 26. Testing

The normal verification command is:

```powershell
python -m pytest -q
```

Use `python -m pytest` rather than `pytest` so it works even when the Scripts folder is not on `PATH`. On a new machine, `pip install -r requirements-dev.txt` installs the application's packages plus the test tools. `pypdf`, which the export tests use to read PDFs back, is part of `requirements.txt`.

Tests cover the repository, CRUD, validation, composite keys, transactions, foreign keys, relationship operations, every service, export, import, startup and the main window.

### Conventions
- **Assumption tests.** `tests/test_schema_assumptions.py` (no cascading foreign keys, single-column keys on the main tables) runs against the real database read-only as well as the test copy; `tests/test_repository_dialect.py` pins the SQL dialect and exercises the repository through another one. Both explain what to do if they fail.
- **Two backends.** The same suite runs on SQLite (the default) and, with `MCM_TEST_BACKEND=postgres`, on PostgreSQL. A test that is about SQLite itself must be marked `@pytest.mark.sqlite_only`; see PostgreSQL Backend.
- **Test database.** Tests that write use `tests/Musi_crud_test.db`, never `Musi.db`. In window tests use the `crud_window` fixture, which constructs `MainWindow` and then points it at that database.
- **`crud_window` caveat.** `MainWindow` loads its first table from the production database before the fixture redirects it. Call `load_table_data()` yourself after creating rows, and remember that `_navigate_to_related_value()` only reloads if the table combo's selection really changes.
- **Never assume production data.** `Musi.db` changes as it is used (a report that had rows can become empty). Create synthetic rows with an unmistakable prefix such as `Zzz`, assert on those, and delete them in `finally`. Assert before/after differences, not absolute counts.
- **Artwork folder.** `tests/test_main_window.py` has an autouse fixture, `isolated_artwork_folder`, that points `config.ARTWORK_FOLDER` at a throwaway directory for every test in the file. Keep it: record IDs in the test database overlap real ones, so without it deleting a test record could delete the cover of a real record with the same ID.
- **Files and folders.** Use `tmp_path`, and point `config.DATABASE_FILE`, `BACKUP_FOLDER` and `LOG_FOLDER` at it with `monkeypatch`.
- **Dialogs.** `QMessageBox.question/information/warning` and `QFileDialog` block waiting for a click, even with `QT_QPA_PLATFORM=offscreen`. Patch them (`patch("main.QMessageBox.question", ...)`) in every test that could reach one.
- **Logging.** `initialise_logger()` changes the root logger, a process-wide singleton. Restore its handlers and level afterwards.
- **Key presses.** To test a real key combination, show and activate the window, send it with `QTest.keyClick`, and `hide()` the window afterwards. Do not `close()` it: closing disconnects the shared database.
- **Qt items.** Read what you need from a `QTableWidgetItem` before triggering anything that rebuilds the table; the item is deleted by the rebuild.
- **Windows and open files.** Never use `with sqlite3.connect(...) as c:` to manage a connection; it does not close it. Use `with contextlib.closing(sqlite3.connect(...)) as c:` (and `c.commit()` where it writes). An unclosed connection is invisible on Linux and macOS and breaks replacing, deleting and cleaning up files on Windows.
- Running the tests changes `Musi.db` and `Musi_crud_test.db` slightly. Restore them with `git checkout -- Musi.db tests/Musi_crud_test.db` before committing, and add files to git by name.

## 27. Development Workflow

A safe development cycle is:

```text
1. Modify one architectural layer
2. Add/update focused tests
3. Run pytest -q
4. Inspect the result
5. Commit
6. Push
7. Continue
```

Keeping commits aligned with completed, passing milestones makes regressions easier to identify.

## 28. Rules for Future Development

### Do not bypass `DatabaseManager`
Do not introduce independent `sqlite3.connect(...)` calls in application code.

### Do not duplicate repository CRUD
Use `Repository` for generic table operations instead of adding repeated SELECT/INSERT/UPDATE/DELETE implementations.

### Do not duplicate relationship logic
Use the generic relationship-operation layer for supported relationship types.

### Keep schema knowledge centralized
Use schema and relationship metadata rather than scattering table structure throughout the UI.

### Keep UI database-agnostic
The UI should ask services to perform application operations rather than constructing SQL.

## 29. State of `main.py`

The goal set out earlier has been reached: `main.py` contains no SQL. Every table load, save and delete goes through `Repository`; related records go through `core.relationships` and `core.relationship_operations`; behavior with rules (schedules, Discogs, reports, search, import) goes through a service. What `main.py` still asks of `DatabaseManager` is schema metadata only (`columns()`, `primary_key()`).

```text
main.py (MainWindow)
   │
   ▼
Services ── Repository / Relationship Operations
                 │
                 ▼
          DatabaseContext
           │            │
           ▼            ▼
   DatabaseManager  SchemaManager
           │
           ▼
         SQLite
```

Known loose ends:

- Not every Qt dialog path is covered by tests.

## 30. Adding a New Entity

Preferred sequence:

1. Ensure the SQLite schema is correct.
2. Ensure primary/foreign keys are correct.
3. Ensure `SchemaManager` discovers the table.
4. Use `Repository` for generic CRUD.
5. Add a service for application-specific behavior.
6. Add relationship metadata if needed.
7. Add focused pytest coverage.
8. Run `pytest -q`.
9. Wire the UI only after the infrastructure tests pass.

## 31. Database Architecture at a Glance

```text
                         APPLICATION
                              │
                         ┌────▼────┐
                         │   UI    │
                         └────┬────┘
                              │
                         ┌────▼────┐
                         │Services │
                         └────┬────┘
                              │
                ┌─────────────┴─────────────┐
                │                           │
        ┌───────▼────────┐        ┌────────▼─────────┐
        │   Repository   │        │   Relationship   │
        │ Generic CRUD   │        │   Operations     │
        └───────┬────────┘        └────────┬─────────┘
                │                           │
                └─────────────┬─────────────┘
                              │
                       ┌──────▼──────┐
                       │ Database    │
                       │   Context   │
                       └──────┬──────┘
                              │
                    ┌─────────┴─────────┐
                    │                   │
             ┌──────▼──────┐     ┌──────▼──────┐
             │  Database   │     │   Schema    │
             │   Manager   │     │   Manager   │
             └──────┬──────┘     └─────────────┘
                    │
                    ▼
                 SQLite
```

## 32. Final Architectural Principle

> **Application behavior belongs above the database infrastructure; database mechanics belong below it.**

`DatabaseManager` owns SQLite access.

`SchemaManager` understands database structure.

`Repository` provides generic table operations.

`Relationship Operations` provide generic relationship behavior.

`Services` express application-level operations.

The UI presents those operations to the user.

Keeping these responsibilities separate is what makes the architecture maintainable and allows the application to evolve without returning to table-specific SQL throughout the codebase.
