"""
Global application configuration.
"""

import os
from pathlib import Path

APP_NAME = "Music Collection Manager"
APP_VERSION = "1.0.0"

ROOT_DIR = Path(__file__).resolve().parent

DATABASE_FILE = ROOT_DIR / "Musi.db"

# Which database the application uses: "sqlite" (the default: the file
# above) or "postgres". Chosen with the MCM_DATABASE_BACKEND environment
# variable, so nothing about it is saved in a file.
DATABASE_BACKEND = os.environ.get("MCM_DATABASE_BACKEND", "sqlite").strip().lower()

# Connection string for the PostgreSQL backend, for example
#   postgresql://user:password@host:5432/musi
# Read from the environment so that no password is kept in a file.
POSTGRES_DSN = os.environ.get("MCM_POSTGRES_DSN", "")

BACKUP_FOLDER = ROOT_DIR / "backups"

LOG_FOLDER = ROOT_DIR / "logs"

EXPORT_FOLDER = ROOT_DIR / "exports"

ARTWORK_FOLDER = ROOT_DIR / "artwork"

RESOURCE_FOLDER = ROOT_DIR / "resources"

ICON_FOLDER = RESOURCE_FOLDER / "icons"

THEME_FOLDER = RESOURCE_FOLDER / "themes"

SETTINGS_FILE = ROOT_DIR / "settings.json"

LOG_LEVEL = "INFO"

AUTO_BACKUP = True

MAX_BACKUPS = 30

WINDOW_WIDTH = 1600

WINDOW_HEIGHT = 900

ORGANIZATION = "Gradone Software"

APPLICATION = "MusicCollectionManager"