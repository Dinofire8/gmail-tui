"""Messages kept on disk until they're sent: drafts, and the outbox built on them.

Each message has its own folder, holding message.json and its attachments. Whoever
holds the folder's lock may change it, so two running copies of the app can't both
send a message, and the lock of an app that died is free again.
"""

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from gmail_tui import config, jsonfile
from gmail_tui.compose import Draft
from gmail_tui.models import Attachment

try:
    import fcntl
except ImportError:  # Windows: nothing guards against a second copy of the app
    fcntl = None

DRAFT = "draft"
FIELDS = ("to", "cc", "subject", "body", "in_reply_to", "references", "markdown")


@dataclass
class Saved:
    account: str
    draft: Draft
    state: str = DRAFT
    send_at: float = 0
    message_id: str = ""
    note: str = ""  # why it failed, or what to know before sending it
    cursor: tuple[int, int] = (0, 0)
    saved_at: float = 0
    id: str = ""
    files: list[str] = field(default_factory=list)  # attachment names


def _root() -> Path:
    return config.CONFIG_DIR / "messages"


def _sync_folder(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # not every file system can
    finally:
        os.close(fd)


def write_private(path: Path, data: bytes) -> None:
    """Replace a file in one step, readable only by the user."""
    tmp = path.with_name(f".{path.name}-{uuid.uuid4().hex[:8]}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    _sync_folder(path.parent)


def parse(text: str | bytes, ident: str) -> tuple[Saved, list[dict]]:
    """The message and its attachments, as listed in message.json. Raises ValueError."""
    try:
        data = json.loads(text)
        draft = {name: value for name, value in {**data["draft"]}.items() if name in FIELDS}
        files = [{name: f[name] for name in ("filename", "content_type", "file")} for f in data["attachments"]]
        row, column = data["cursor"]
        saved = Saved(
            data["account"], Draft(**draft), data["state"], data["send_at"], data["message_id"],
            data["note"], (row, column), data["saved_at"], ident, [f["filename"] for f in files],
        )
        texts = [
            saved.account, saved.state, saved.message_id, saved.note,
            *(value for name, value in draft.items() if name != "markdown"),
            *(value for f in files for value in f.values()),
        ]
        sound = (
            all(isinstance(t, str) for t in texts)
            and isinstance(row, int) and isinstance(column, int)
            and isinstance(saved.send_at, int | float) and isinstance(saved.saved_at, int | float)
            # The names are used as paths, so they can only be what save() makes them.
            and all(re.fullmatch("[0-9a-f]{64}", f["file"]) for f in files)
        )
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        raise ValueError("Not a saved message") from error
    if not sound:
        raise ValueError("Not a saved message")
    return saved, files


def _read(folder: Path) -> tuple[Saved, list[dict]] | None:
    try:
        return parse((folder / "message.json").read_bytes(), folder.name)
    except (OSError, ValueError):
        return None


class Hold:
    """Exclusive use of one saved message."""

    def __init__(self, ident: str, fd: int) -> None:
        self.id = ident
        self.folder = _root() / ident
        self._fd: int | None = fd
        self._mutex = threading.Lock()

    def __enter__(self) -> "Hold":
        return self

    def __exit__(self, *_) -> None:
        self.release()

    def release(self) -> None:
        with self._mutex:
            fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    def load(self) -> Saved | None:
        """The message with its attachments. Raises OSError if one is missing."""
        found = _read(self.folder)
        if found is None:
            return None
        saved, files = found
        saved.draft.attachments = [
            Attachment(f["filename"], f["content_type"], (self.folder / f["file"]).read_bytes())
            for f in files
        ]
        return saved

    def save(self, saved: Saved) -> None:
        files = []
        with self._mutex:
            if self._fd is None:
                raise OSError("This message is no longer open.")
            for item in saved.draft.attachments:
                name = hashlib.sha256(item.data).hexdigest()
                if not (self.folder / name).exists():
                    write_private(self.folder / name, item.data)
                files.append(
                    {"filename": item.filename, "content_type": item.content_type, "file": name}
                )
            saved.id, saved.files = self.id, [f["filename"] for f in files]
            data = {
                "account": saved.account,
                "state": saved.state,
                "send_at": saved.send_at,
                "message_id": saved.message_id,
                "note": saved.note,
                "cursor": list(saved.cursor),
                "saved_at": saved.saved_at,
                "draft": {name: getattr(saved.draft, name) for name in FIELDS},
                "attachments": files,
            }
            write_private(self.folder / "message.json", json.dumps(data, indent=1).encode())
            keep = {"message.json", "lock", *(f["file"] for f in files)}
            for path in self.folder.iterdir():
                if path.name not in keep:
                    try:
                        path.unlink()
                    except OSError:
                        pass  # left over, but the message itself is saved

    def delete(self) -> None:
        with self._mutex:
            (self.folder / "message.json").unlink(missing_ok=True)
            _sync_folder(self.folder)
            shutil.rmtree(self.folder, ignore_errors=True)


def _lock(ident: str) -> Hold | None:
    try:
        fd = os.open(_root() / ident / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    except FileNotFoundError:
        return None
    if fcntl:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
    return Hold(ident, fd)


def create() -> Hold:
    ident = uuid.uuid4().hex
    _root().mkdir(parents=True, exist_ok=True, mode=0o700)
    (_root() / ident).mkdir(mode=0o700)
    held = _lock(ident)
    if held is None:
        raise OSError("Couldn't lock the new draft.")
    return held


def hold(ident: str) -> Hold | None:
    """None if the message is gone, or in use here or in another copy of the app."""
    held = _lock(ident)
    if held and not (held.folder / "message.json").exists():
        held.release()
        return None
    return held


def saved_messages() -> list[Saved]:
    """Everything on disk, latest first. Attachments are only named, not loaded."""
    try:
        folders = [f for f in _root().iterdir() if f.is_dir()]
    except OSError:
        return []
    found = []
    for folder in folders:
        if item := _read(folder):
            found.append(item[0])
        else:
            _clean(folder)
    return sorted(found, key=lambda s: s.saved_at, reverse=True)


def _clean(folder: Path) -> None:
    """Remove what a crash left of a message that was never saved or was being deleted.

    A damaged message is kept, but no longer looked at.
    """
    path = folder / "message.json"
    if path.exists():
        if held := _lock(folder.name):
            with held:
                try:
                    parse(path.read_bytes(), folder.name)
                except ValueError:
                    jsonfile.set_aside(path)
                except OSError:
                    pass
        return
    if any(folder.glob("message.json.bak*")):
        return
    try:
        old = time.time() - folder.stat().st_mtime > 24 * 3600
    except OSError:
        return
    if old and not (folder / "message.json").exists() and (held := _lock(folder.name)):
        with held:
            held.delete()


def drafts() -> list[Saved]:
    return [s for s in saved_messages() if s.state == DRAFT]


def discard(ident: str, states: tuple[str, ...]) -> bool:
    """Delete a message for good, unless it's in use or has moved on to another state."""
    held = hold(ident)
    if held is None:
        return False
    with held:
        found = _read(held.folder)
        if not found or found[0].state not in states:
            return False
        held.delete()
        return True
