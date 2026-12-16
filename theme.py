"""
=========================================================
Music Collection Manager
Themes
=========================================================

Milestone 9A (1/N)

Three looks, chosen from the View menu and remembered in the
settings:

* "system" - the application's own look. Nothing is changed.
* "light"  - qt-material, light blue.
* "dark"   - qt-material, dark blue.

qt-material replaces the application's style with Fusion and installs
a stylesheet. Going back to "system" therefore has to clear the
stylesheet AND put the original style back, which is why the
original style is remembered before the first change.

Applying a theme is cosmetic, so it must never stop the application:
if qt-material is not installed or fails, ThemeError is raised, the
look is returned to "system", and the caller just reports it.
"""

from __future__ import annotations

import logging

from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

logger = logging.getLogger(__name__)

DEFAULT_THEME = "system"

# theme name -> qt-material theme file (None: leave the look alone)
THEMES: dict[str, str | None] = {
    "system": None,
    "light": "light_blue.xml",
    "dark": "dark_blue.xml",
}

# qt-material's default spacing is generous: -2 keeps the record
# details and the lists under them (a Schedule, a record's songs) at
# a usable height.
DENSITY_SCALE = "-2"

THEME_LABELS: dict[str, str] = {
    "system": "System default",
    "light": "Light",
    "dark": "Dark",
}


class ThemeError(Exception):
    """Raised when a theme cannot be applied."""


_original_style: str | None = None
_current: str = DEFAULT_THEME


def normalise_theme(value: object) -> str:
    """The theme name if it is a known one, otherwise the default."""

    if isinstance(value, str) and value in THEMES:
        return value

    return DEFAULT_THEME


def current_theme() -> str:
    """The theme in effect now."""

    return _current


def apply_theme(app: QApplication, name: object) -> None:
    """
    Apply a theme to the application. An unknown name means "system".
    Raises ThemeError, after restoring the system look, on failure.
    """

    global _original_style, _current

    name = normalise_theme(name)

    if _original_style is None:
        _original_style = app.style().objectName()

    theme_file = THEMES[name]

    if theme_file is None:
        _restore_system_look(app)
        return

    try:
        from qt_material import apply_stylesheet
    except ImportError as exc:
        _restore_system_look(app)
        raise ThemeError(
            "the qt-material package is not installed"
        ) from exc

    try:
        apply_stylesheet(
            app, theme=theme_file, extra={"density_scale": DENSITY_SCALE}
        )
    except Exception as exc:  # cosmetic: any failure must degrade, not crash
        logger.warning("Could not apply theme %s: %s", name, exc, exc_info=True)
        _restore_system_look(app)
        raise ThemeError(str(exc) or exc.__class__.__name__) from exc

    _current = name


def _restore_system_look(app: QApplication) -> None:
    global _current

    if _current != DEFAULT_THEME:
        app.setStyleSheet("")

        if _original_style:
            app.setStyle(_original_style)

        # qt-material also changes a colour in the application palette;
        # an empty palette puts back the style's and the system's own.
        app.setPalette(QPalette())

        # Clearing the stylesheet does not give widgets their palette
        # back: every label, field, header and scroll bar kept the
        # theme's text colour (a pale blue). The application sets no
        # palette of its own, so an empty one is the right state.
        for widget in app.allWidgets():
            widget.setPalette(QPalette())

    _current = DEFAULT_THEME
