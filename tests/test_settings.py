"""
=========================================================
Music Collection Manager
Settings Tests
=========================================================

pytest tests for core/settings.py.

Every test isolates itself by monkeypatching config.SETTINGS_FILE
to a pytest tmp_path - none of these touch the real project's
settings.json.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import config
from core.settings import Settings


@pytest.fixture()
def settings_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_FILE", path)
    return path


def test_first_run_creates_defaults_and_saves_file(
    settings_file: Path,
) -> None:
    settings = Settings()

    assert settings_file.exists()
    assert settings.get("theme") == "system"
    assert settings.get("window_width") == config.WINDOW_WIDTH
    assert settings.get("window_height") == config.WINDOW_HEIGHT
    assert settings.get("maximized") is False


def test_existing_file_is_loaded_as_is(settings_file: Path) -> None:
    settings_file.write_text(
        json.dumps({"theme": "dark", "custom_key": "custom_value"}),
        encoding="utf-8",
    )

    settings = Settings()

    assert settings.get("theme") == "dark"
    assert settings.get("custom_key") == "custom_value"
    # Defaults are only applied on first run (no file yet) - an
    # existing file is trusted as-is, so a key that was never
    # written is simply absent, not backfilled.
    assert settings.get("window_width") is None


def test_get_returns_default_for_missing_key(
    settings_file: Path,
) -> None:
    settings = Settings()

    assert settings.get("does_not_exist") is None
    assert settings.get("does_not_exist", "fallback") == "fallback"


def test_set_persists_to_file(settings_file: Path) -> None:
    settings = Settings()

    settings.set("theme", "dark")

    reloaded = json.loads(settings_file.read_text(encoding="utf-8"))
    assert reloaded["theme"] == "dark"


def test_set_is_visible_to_a_new_instance(settings_file: Path) -> None:
    first = Settings()
    first.set("theme", "dark")
    first.set("custom_key", "custom_value")

    second = Settings()

    assert second.get("theme") == "dark"
    assert second.get("custom_key") == "custom_value"

# ============================================================
# Damaged, unreadable and unwritable files
# ============================================================


def test_a_corrupt_file_falls_back_to_defaults_and_is_kept(
    settings_file: Path,
) -> None:
    settings_file.write_text("{ this is not json", encoding="utf-8")

    settings = Settings()

    assert settings.get("theme") == "system"
    assert settings.get("window_width") == config.WINDOW_WIDTH
    # Set aside, not destroyed, so a hand-edited file is not lost.
    bad = settings_file.with_name("settings.json.bad")
    assert bad.read_text(encoding="utf-8") == "{ this is not json"
    assert not settings_file.exists()


def test_a_file_that_is_not_a_settings_object_falls_back(
    settings_file: Path,
) -> None:
    settings_file.write_text("[1, 2, 3]", encoding="utf-8")

    settings = Settings()

    assert settings.get("theme") == "system"
    assert settings_file.with_name("settings.json.bad").exists()


def test_the_next_save_after_a_corrupt_file_writes_a_good_one(
    settings_file: Path,
) -> None:
    settings_file.write_text("garbage", encoding="utf-8")

    Settings().set("theme", "dark")

    assert json.loads(settings_file.read_text(encoding="utf-8"))["theme"] == "dark"


def test_a_file_that_cannot_be_written_does_not_stop_the_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A directory where the file should be: opening it for writing fails.
    blocked = tmp_path / "settings.json"
    blocked.mkdir()
    monkeypatch.setattr(config, "SETTINGS_FILE", blocked)

    settings = Settings()  # first run tries to save defaults: must not raise
    settings.set("theme", "dark")

    # The value still works for the rest of the session.
    assert settings.get("theme") == "dark"


def test_update_changes_several_values_in_one_write(settings_file: Path) -> None:
    settings = Settings()

    settings.update({"window_width": 1000, "window_height": 700, "theme": "dark"})

    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert (saved["window_width"], saved["window_height"], saved["theme"]) == (
        1000,
        700,
        "dark",
    )


def test_first_run_defaults_include_the_window_and_table_choices(
    settings_file: Path,
) -> None:
    settings = Settings()

    assert settings.get("window_x") is None
    assert settings.get("window_y") is None
    assert settings.get("last_table") is None
    assert settings.get("last_tab") == 0
