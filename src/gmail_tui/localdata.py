"""Small private JSON files, one of each kind per account."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from gmail_tui import config


def path_for(kind: str, email: str) -> Path:
    account = hashlib.sha256(email.lower().encode()).hexdigest()[:16]
    return config.CONFIG_DIR / "insights" / f"{kind}-{account}.json"


def load(kind: str, email: str) -> dict:
    """The saved data, or an empty dict if there is none or it's unreadable."""
    try:
        data = json.loads(path_for(kind, email).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(kind: str, email: str, data: dict) -> None:
    path = path_for(kind, email)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    handle, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # created as 0600
    try:
        with open(handle, "w") as f:
            json.dump(data, f, ensure_ascii=True, separators=(",", ":"))
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def delete(kind: str, email: str) -> None:
    path_for(kind, email).unlink(missing_ok=True)
