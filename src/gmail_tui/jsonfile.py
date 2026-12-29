"""Small private files next to the config, safe to share between running copies of the app."""

import contextlib
import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

from gmail_tui import config

try:
    import fcntl
except ImportError:  # Windows: nothing guards against a second copy of the app
    fcntl = None

PATIENCE = 10  # seconds to wait for another copy of the app
CONTENTS = {
    "accounts": "The list of accounts",
    "accents": "The colors of your accounts",
    "autopilot": "Your mail rules",
    "calendar": "Your calendar",
    "cache": "The mail saved on this computer",
    "calendars": "The list of subscribed calendars",
    "config": "The settings file",
    "edition": "The last Daily Edition",
    "message": "One of your drafts or unsent messages",
    "later": "Your snoozes and reminders",
    "people": "Your nicknames and notes",
    "scan": "The mail history for Insights",
    "searches": "Your saved searches",
    "secrets": "The file with your app passwords",
    "sprints": "Your sprint history",
    "templates": "Your snippets",
    "unsubscribed": "The list of what you unsubscribed from",
}
notices: list[str] = []  # what was found damaged, for the app to show

_mutex = threading.RLock()
_depth = 0


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """Keep other threads and other copies of the app from changing files meanwhile.

    Load, change and save inside it, or somebody else's change may be lost.
    """
    global _depth
    if not _mutex.acquire(timeout=PATIENCE):
        raise OSError("Another part of gmail-tui is busy saving. Try again.")
    try:
        handle = _lock_file() if fcntl and not _depth else None
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if handle is not None:
                os.close(handle)
    finally:
        _mutex.release()


def _lock_file() -> int:
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    handle = os.open(config.CONFIG_DIR / "write.lock", os.O_RDWR | os.O_CREAT, 0o600)
    until = time.monotonic() + PATIENCE
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() >= until:
                os.close(handle)
                raise OSError("Another copy of gmail-tui is busy saving. Try again.") from None
            time.sleep(0.02)
        except OSError:
            return handle  # some network folders can't lock


def write_private(path: Path, data: bytes) -> None:
    """Replace a file in one step, readable only by the user."""
    path = path.resolve()  # follow a symlink into dotfiles
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def set_aside(path: Path) -> None:
    """Keep a damaged file under another name, and have the app say so."""
    number = ""
    while (kept := path.with_name(f"{path.name}.bak{number}")).exists():
        number = int(number or 1) + 1
    what = CONTENTS.get(path.stem.partition("-")[0], path.name)
    try:
        os.replace(path, kept)
    except OSError as error:
        notices.append(f"{what} can't be read: {error.strerror}")
    else:
        notices.append(f"{what} can't be read, so it was put aside. The old file is {kept}")


def read_json(name: str, kind: type = object):
    """The file's contents, or None if it's missing. A damaged file is set aside."""
    path = config.CONFIG_DIR / name

    def read():
        data = json.loads(path.read_text())
        if not isinstance(data, kind):
            raise ValueError
        return data

    try:
        return read()
    except OSError:
        return None
    except (ValueError, RecursionError):
        pass
    with contextlib.suppress(OSError), locked():
        try:
            return read()  # another copy of the app may have dealt with it
        except (ValueError, RecursionError):
            set_aside(path)
    return None


def write_json(name: str, data, compact: bool = False) -> None:
    style = {"separators": (",", ":")} if compact else {"indent": 2}
    write_private(config.CONFIG_DIR / name, json.dumps(data, **style).encode())
