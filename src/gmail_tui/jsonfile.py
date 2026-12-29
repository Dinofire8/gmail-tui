"""Small private JSON files next to the config."""

import contextlib
import json
import os

from gmail_tui import config


def read_json(name: str):
    """The file's contents, or None if it's missing or damaged."""
    path = config.CONFIG_DIR / name
    try:
        return json.loads(path.read_text())
    except OSError:
        return None
    except ValueError:
        with contextlib.suppress(OSError):
            os.replace(path, path.with_suffix(".json.bak"))
        return None


def write_json(name: str, data) -> None:
    path = config.CONFIG_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # subjects are private
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
