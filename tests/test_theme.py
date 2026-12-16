"""
=========================================================
Music Collection Manager
Theme Tests
=========================================================

Milestone 9A (1/N)

pytest tests for theme.py. Each test puts the application back to the
system look afterwards, so no stylesheet leaks into other tests.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from theme import (
    DEFAULT_THEME,
    THEME_LABELS,
    THEMES,
    ThemeError,
    apply_theme,
    current_theme,
    normalise_theme,
)


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication([])
    yield app


@pytest.fixture(autouse=True)
def back_to_system_look(qapp: QApplication) -> Iterator[None]:
    yield
    apply_theme(qapp, "system")


def test_there_is_a_label_for_every_theme() -> None:
    assert set(THEME_LABELS) == set(THEMES)
    assert DEFAULT_THEME in THEMES


@pytest.mark.parametrize("name", ["system", "light", "dark"])
def test_known_names_are_kept(name: str) -> None:
    assert normalise_theme(name) == name


@pytest.mark.parametrize("value", ["purple", "", "DARK", None, 3, ["dark"]])
def test_anything_else_means_the_default(value: object) -> None:
    assert normalise_theme(value) == DEFAULT_THEME


def test_the_system_theme_changes_nothing(qapp: QApplication) -> None:
    before_sheet = qapp.styleSheet()
    before_style = qapp.style().objectName()

    apply_theme(qapp, "system")

    assert current_theme() == "system"
    assert qapp.styleSheet() == before_sheet
    assert qapp.style().objectName() == before_style


def test_dark_and_light_install_different_stylesheets(qapp: QApplication) -> None:
    apply_theme(qapp, "dark")
    dark = qapp.styleSheet()
    assert current_theme() == "dark"
    assert dark

    apply_theme(qapp, "light")
    light = qapp.styleSheet()
    assert current_theme() == "light"
    assert light and light != dark


def test_going_back_to_system_restores_the_original_look(
    qapp: QApplication,
) -> None:
    original_style = qapp.style().objectName()
    original_sheet = qapp.styleSheet()

    apply_theme(qapp, "dark")
    assert qapp.styleSheet() != original_sheet

    apply_theme(qapp, "system")

    assert qapp.styleSheet() == original_sheet
    assert qapp.style().objectName() == original_style
    assert current_theme() == "system"


@pytest.mark.parametrize("name", ["dark", "light"])
def test_the_palette_comes_back_too(qapp: QApplication, name: str) -> None:
    """qt-material also changes a colour in the application palette, so
    clearing the stylesheet and the style alone left the system look
    subtly different from a fresh start."""

    original = QPalette(qapp.palette())

    apply_theme(qapp, name)
    apply_theme(qapp, "system")

    assert qapp.palette() == original


@pytest.mark.parametrize(
    "sequence",
    [["dark"], ["light"], ["dark", "light"], ["light", "dark", "light"]],
)
def test_widgets_in_a_window_get_their_text_colour_back(
    qapp: QApplication, sequence: list[str]
) -> None:
    """
    Clearing a stylesheet does not give widgets their palette back: after
    a theme, every field, label and header kept the theme's accent colour
    as its text colour (a pale blue). Children inside a parent window, as
    in the application, show it; a lone top-level widget does not.
    """

    window = QWidget()
    layout = QVBoxLayout(window)
    widgets = [QLineEdit("text"), QSpinBox(), QLabel("label")]
    for widget in widgets:
        layout.addWidget(widget)
    window.show()
    QApplication.processEvents()
    role = QPalette.ColorRole.Text
    originals = [w.palette().color(role) for w in widgets]

    for name in sequence:
        apply_theme(qapp, name)
        QApplication.processEvents()
    apply_theme(qapp, "system")
    QApplication.processEvents()

    for widget, original in zip(widgets, originals):
        assert widget.palette().color(role) == original, (
            f"{type(widget).__name__} kept a theme colour after {sequence}"
        )

    window.close()


def test_an_unknown_theme_is_treated_as_system(qapp: QApplication) -> None:
    apply_theme(qapp, "dark")

    apply_theme(qapp, "nonsense")

    assert current_theme() == "system"
    assert qapp.styleSheet() == ""


def test_a_missing_qt_material_is_reported_and_changes_nothing(
    qapp: QApplication,
) -> None:
    with patch.dict(sys.modules, {"qt_material": None}):
        with pytest.raises(ThemeError, match="not installed"):
            apply_theme(qapp, "dark")

    assert current_theme() == "system"
    assert qapp.styleSheet() == ""


def test_a_failure_while_applying_restores_the_system_look(
    qapp: QApplication,
) -> None:
    apply_theme(qapp, "light")  # something to be undone
    assert qapp.styleSheet()

    with patch("qt_material.apply_stylesheet", side_effect=ValueError("bad theme")):
        with pytest.raises(ThemeError, match="bad theme"):
            apply_theme(qapp, "dark")

    assert current_theme() == "system"
    assert qapp.styleSheet() == ""

