"""Knowing whether another copy of the app is running."""

import contextlib
import os
from collections.abc import Iterator

from gmail_tui import config
from gmail_tui.jsonfile import fcntl


def _lock(kind: int) -> int | None:
    """An open, locked file, or None if a copy of the app has it."""
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    handle = os.open(config.CONFIG_DIR / "running.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(handle, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(handle)
        return None
    except OSError:
        pass  # some network folders can't lock
    return handle


@contextlib.contextmanager
def running() -> Iterator[bool]:
    """Held while the app is open. Several copies may be. False while a backup is being restored."""
    try:
        handle = _lock(fcntl.LOCK_SH) if fcntl else -1
    except OSError:
        handle = -1  # the folder can't be written, which the app reports by itself
    try:
        yield handle is not None
    finally:
        if handle not in (None, -1):
            os.close(handle)


@contextlib.contextmanager
def alone() -> Iterator[bool]:
    """Keeps the app from starting meanwhile. False if a copy is already running."""
    handle = _lock(fcntl.LOCK_EX) if fcntl else -1
    try:
        yield handle is not None
    finally:
        if handle not in (None, -1):
            os.close(handle)
