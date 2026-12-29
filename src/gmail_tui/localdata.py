"""Small private JSON files, one of each kind per account."""

import hashlib
from pathlib import Path

from gmail_tui import config
from gmail_tui.jsonfile import read_json, set_aside, write_json


def path_for(kind: str, email: str) -> Path:
    account = hashlib.sha256(email.lower().encode()).hexdigest()[:16]
    return config.CONFIG_DIR / "insights" / f"{kind}-{account}.json"


def _name(kind: str, email: str) -> str:
    return str(path_for(kind, email).relative_to(config.CONFIG_DIR))


def load(kind: str, email: str) -> dict:
    """The saved data, or an empty dict if there is none or it's unreadable."""
    return read_json(_name(kind, email), dict) or {}


def save(kind: str, email: str, data: dict) -> None:
    folder = path_for(kind, email).parent
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    write_json(_name(kind, email), data, compact=True)


def reject(kind: str, email: str) -> None:
    """Keep data that makes no sense out of the way, so that it isn't overwritten."""
    if path_for(kind, email).exists():
        set_aside(path_for(kind, email))


def delete(kind: str, email: str) -> None:
    path_for(kind, email).unlink(missing_ok=True)
