"""
Application settings.

A small JSON file (config.SETTINGS_FILE) holding the user's own
choices: window size and position, the table last viewed, the theme.

Settings must never stop the application from starting or closing,
so a damaged or unreadable file falls back to the defaults (the bad
file is kept next to it with a ".bad" ending, not destroyed), and a
file that cannot be written is logged and otherwise ignored - the
values still work for the rest of the session.
"""

import json
import logging
import os
from typing import Any

import config

logger = logging.getLogger(__name__)


def default_settings() -> dict[str, Any]:
    return {
        "theme": "system",
        "window_width": config.WINDOW_WIDTH,
        "window_height": config.WINDOW_HEIGHT,
        "window_x": None,
        "window_y": None,
        "maximized": False,
        "last_table": None,
        "last_tab": 0,
    }


class Settings:

    def __init__(self):

        self.filename = config.SETTINGS_FILE

        self.data = {}

        self.load()

    def load(self):

        if not self.filename.exists():

            self.data = default_settings()

            self.save()

            return

        try:

            with open(self.filename, "r", encoding="utf-8") as file:

                loaded = json.load(file)

        except (OSError, ValueError) as exc:

            logger.warning(
                "Could not read settings %s: %s", self.filename, exc
            )

            self._keep_bad_file()

            self.data = default_settings()

            return

        if not isinstance(loaded, dict):

            logger.warning(
                "Settings file %s does not hold a settings object.",
                self.filename,
            )

            self._keep_bad_file()

            self.data = default_settings()

            return

        self.data = loaded

    def _keep_bad_file(self):
        """Set an unusable settings file aside rather than overwrite it."""

        bad = self.filename.with_name(self.filename.name + ".bad")

        try:

            os.replace(self.filename, bad)

        except OSError as exc:

            logger.warning("Could not set %s aside: %s", self.filename, exc)

    def save(self):

        try:

            with open(self.filename, "w", encoding="utf-8") as file:

                json.dump(
                    self.data,
                    file,
                    indent=4
                )

        except OSError as exc:

            logger.warning(
                "Could not save settings to %s: %s", self.filename, exc
            )

    def get(self, key, default=None):

        return self.data.get(key, default)

    def set(self, key, value):

        self.data[key] = value

        self.save()

    def update(self, values):
        """Change several settings and write the file once."""

        self.data.update(values)

        self.save()
