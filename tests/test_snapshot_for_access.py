"""
tools/snapshot_for_access.py: a read-only copy of the database for Access.

Works on copies of the CRUD test database in pytest's tmp_path; the real
database is never touched.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from tools.snapshot_for_access import SnapshotError, main, make_snapshot

TEST_DATABASE = Path(__file__).resolve().parent / "Musi_crud_test.db"


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    target = tmp_path / "source.db"
    shutil.copy2(TEST_DATABASE, target)
    return target


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(path: Path) -> dict[str, int]:
    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as c:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: c.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def is_read_only(path: Path) -> bool:
    return not (path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def test_the_copy_has_every_table_and_row(source: Path, tmp_path: Path) -> None:
    result = make_snapshot(source, tmp_path / "out" / "copy.db")

    assert counts(result.path) == counts(source)
    assert result.tables == counts(source)
    assert len(result.tables) == 11


def test_the_original_is_never_changed(source: Path, tmp_path: Path) -> None:
    before = digest(source)

    make_snapshot(source, tmp_path / "copy.db")

    assert digest(source) == before


def test_the_copy_is_read_only_unless_asked_otherwise(source: Path, tmp_path: Path) -> None:
    locked = make_snapshot(source, tmp_path / "locked.db")
    open_copy = make_snapshot(source, tmp_path / "open.db", writable=True)

    assert locked.read_only and is_read_only(locked.path)
    assert not open_copy.read_only and not is_read_only(open_copy.path)


def test_the_copy_is_sound_and_in_ordinary_journal_mode(source: Path, tmp_path: Path) -> None:
    # A read-only file cannot be opened if it is in WAL mode.
    with closing(sqlite3.connect(source)) as c:
        c.execute("PRAGMA journal_mode = WAL")
    result = make_snapshot(source, tmp_path / "copy.db")

    with closing(sqlite3.connect(f"file:{result.path.as_posix()}?mode=ro", uri=True)) as c:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_a_change_that_is_not_committed_yet_is_not_in_the_copy(source: Path, tmp_path: Path) -> None:
    """The application may be in the middle of a save: the copy is the last
    complete state, never half of one."""

    writer = sqlite3.connect(source, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO Artists (Surname) VALUES ('ZzzNotCommitted')")
    try:
        result = make_snapshot(source, tmp_path / "copy.db")
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    with closing(sqlite3.connect(f"file:{result.path.as_posix()}?mode=ro", uri=True)) as c:
        assert c.execute("SELECT COUNT(*) FROM Artists WHERE Surname = 'ZzzNotCommitted'").fetchone()[0] == 0


def test_running_it_again_refreshes_a_read_only_copy(source: Path, tmp_path: Path) -> None:
    out = tmp_path / "copy.db"
    make_snapshot(source, out)
    with closing(sqlite3.connect(source)) as c:
        c.execute("INSERT INTO Artists (Surname) VALUES ('ZzzAddedLater')")
        c.commit()

    again = make_snapshot(source, out)

    assert again.read_only and is_read_only(out)
    with closing(sqlite3.connect(f"file:{out.as_posix()}?mode=ro", uri=True)) as c:
        assert c.execute("SELECT COUNT(*) FROM Artists WHERE Surname = 'ZzzAddedLater'").fetchone()[0] == 1


def test_no_temporary_file_is_left_behind(source: Path, tmp_path: Path) -> None:
    make_snapshot(source, tmp_path / "copy.db")

    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("copy")) == ["copy.db"]


def test_snapshot_folder_is_created_when_needed(source: Path, tmp_path: Path) -> None:
    result = make_snapshot(source, tmp_path / "a" / "b" / "copy.db")

    assert result.path.exists()


def test_a_missing_original_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="not found"):
        make_snapshot(tmp_path / "nothing.db", tmp_path / "copy.db")


def test_the_copy_cannot_replace_the_original(source: Path) -> None:
    before = digest(source)

    with pytest.raises(SnapshotError, match="cannot replace the original"):
        make_snapshot(source, source)

    assert digest(source) == before


def test_a_file_that_is_not_a_database_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    not_a_database = tmp_path / "text.db"
    not_a_database.write_text("this is not a database", encoding="utf-8")
    out = tmp_path / "copy.db"

    with pytest.raises(SnapshotError, match="Could not copy"):
        make_snapshot(not_a_database, out)

    assert not out.exists() and not out.with_name("copy.db.tmp").exists()


def test_a_failed_refresh_leaves_the_previous_copy_in_place(source: Path, tmp_path: Path) -> None:
    out = tmp_path / "copy.db"
    make_snapshot(source, out)
    kept = digest(out)
    broken = tmp_path / "broken.db"
    broken.write_text("not a database", encoding="utf-8")

    with pytest.raises(SnapshotError):
        make_snapshot(broken, out)

    assert digest(out) == kept


def test_the_command_line(source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "copy.db"

    assert main(["--sqlite", str(source), "--out", str(out)]) == 0

    text = capsys.readouterr().out
    assert "Artists" in text and "read-only" in text and str(out) in text
    assert is_read_only(out)


def test_the_command_line_explains_a_refusal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--sqlite", str(tmp_path / "nothing.db"), "--out", str(tmp_path / "c.db")]) == 2
    assert "No copy made" in capsys.readouterr().err


def _open_handles_on(path: Path) -> list[str]:
    """The file descriptors this process still holds on `path` (Linux)."""

    found = []
    for fd in Path("/proc/self/fd").iterdir():
        try:
            if fd.resolve() == path.resolve():
                found.append(fd.name)
        except OSError:
            pass
    return found


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc (Linux)")
def test_no_file_handle_is_left_open_on_the_copy(source: Path, tmp_path: Path) -> None:
    """
    Windows will not replace a file that anything still has open (SQLite
    opens files without allowing that), so a handle left open after the
    first snapshot made every refresh fail with 'Access is denied'. Linux
    lets you replace an open file, which is why this was only seen on
    Windows. `with sqlite3.connect(...)` does not close the connection.
    """

    import gc

    out = tmp_path / "copy.db"
    gc.disable()  # a handle that waits for garbage collection is still a leak
    try:
        make_snapshot(source, out)
        left = _open_handles_on(out)
    finally:
        gc.enable()

    assert left == []


@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc (Linux)")
def test_a_refresh_works_where_the_system_will_not_replace_an_open_file(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    This is what Windows does: replacing a file that is still open is
    refused with PermissionError ('Access is denied'). Linux allows it, so
    the system is imitated here, and the refresh must still succeed.
    """

    import tools.snapshot_for_access as tool

    real_replace = tool.os.replace
    refused: list[Path] = []

    def replace_like_windows(src: Any, dst: Any) -> None:
        if _open_handles_on(Path(dst)):
            refused.append(Path(dst))
            raise PermissionError(5, "Access is denied", str(dst))
        real_replace(src, dst)

    monkeypatch.setattr(tool.os, "replace", replace_like_windows)
    out = tmp_path / "copy.db"

    make_snapshot(source, out)
    again = make_snapshot(source, out)  # the refresh

    assert refused == []
    assert again.read_only and out.exists()


def test_a_file_that_really_is_in_use_is_explained(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Access has the copy open: say so, and keep the previous copy."""

    import tools.snapshot_for_access as tool

    out = tmp_path / "copy.db"
    make_snapshot(source, out)
    kept = digest(out)

    def always_refused(src: Any, dst: Any) -> None:
        raise PermissionError(5, "Access is denied", str(dst))

    monkeypatch.setattr(tool.os, "replace", always_refused)

    with pytest.raises(SnapshotError, match="in use.*Close Access"):
        make_snapshot(source, out)

    assert digest(out) == kept
    assert not out.with_name("copy.db.tmp").exists()
