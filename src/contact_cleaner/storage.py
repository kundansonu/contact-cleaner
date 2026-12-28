"""Secure local file storage helpers (0700 dirs, 0600 files) for ~/.local_contact_cleaner/."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

APP_DIR = Path.home() / ".local_contact_cleaner"
CONFIG_PATH = APP_DIR / "config.json"
REPORT_JSON_PATH = APP_DIR / "report.json"
REPORT_CSV_PATH = APP_DIR / "report.csv"
STATE_PATH = APP_DIR / "state.json"
BACKUPS_DIR = APP_DIR / "backups"


def ensure_dir_secure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def ensure_app_dirs() -> None:
    ensure_dir_secure(APP_DIR)
    ensure_dir_secure(BACKUPS_DIR)


def write_text_secure(path: Path, content: str) -> None:
    """Atomically write text to path with 0600 owner-only permissions."""
    ensure_dir_secure(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_json_secure(path: Path, payload: Any) -> None:
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    write_text_secure(path, serialized)


def read_json_file(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_review_state(state_path: Path | None = None) -> dict[str, Any]:
    path = state_path or STATE_PATH
    if not path.exists():
        return {"decisions": {}, "icloud_warning_acknowledged": False, "last_backup": None}
    try:
        data = read_json_file(path)
        if not isinstance(data, dict):
            return {"decisions": {}, "icloud_warning_acknowledged": False, "last_backup": None}
        data.setdefault("decisions", {})
        data.setdefault("icloud_warning_acknowledged", False)
        data.setdefault("last_backup", None)
        return data
    except Exception:
        return {"decisions": {}, "icloud_warning_acknowledged": False, "last_backup": None}


def save_review_state(state: dict[str, Any], state_path: Path | None = None) -> Path:
    ensure_app_dirs()
    path = state_path or STATE_PATH
    write_json_secure(path, state)
    return path
