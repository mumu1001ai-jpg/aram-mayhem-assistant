"""Filesystem locations used by the application.

The project is intentionally portable: paths are resolved from the repository
root so it can be started with ``python src/main.py`` from any working
directory.  ``ARAM_ASSISTANT_HOME`` can point at an alternate writable root
(useful for tests and packaged builds).
"""

from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = Path(os.environ.get("ARAM_ASSISTANT_HOME", _DEFAULT_ROOT)).resolve()

CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = PROJECT_ROOT / "logs"
ASSETS_DIR = PROJECT_ROOT / "assets"
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures"

DEFAULT_SETTINGS_PATH = CONFIG_DIR / "settings.json"
DEFAULT_SEED_PATH = DATA_DIR / "seed_16.23.json"
DEFAULT_DB_PATH = CACHE_DIR / "stats.sqlite3"


def resolve_path(value: str | os.PathLike[str] | None, *, default: Path | None = None) -> Path:
    """Resolve a settings path relative to the project root."""

    if value in (None, ""):
        if default is None:
            raise ValueError("path value is empty and no default was supplied")
        return default
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def ensure_runtime_dirs() -> None:
    for directory in (CONFIG_DIR, DATA_DIR, CACHE_DIR, LOG_DIR, ASSETS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
