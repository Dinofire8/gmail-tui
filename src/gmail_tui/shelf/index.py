"""The list of files in an account's mail.

It's kept in the same file as saved mail, so it goes away along with that. Without saved
mail it's only in memory. It starts with the messages that are saved on this computer,
and `look_back` adds what the server says about the rest.
"""

import binascii
import quopri
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import astuple, dataclass
from datetime import datetime

from gmail_tui.client import HEADERS, Folder, MailError, uid_set
from gmail_tui.models import Summary
from gmail_tui.shelf import structure
from gmail_tui.shelf.files import Entry, File, content_at, files_in
from gmail_tui.store import dumps, guarded, loads

PAGE = 100  # messages to ask the server about at a time
BATCH = 10  # saved messages to read at a time
PAUSE = 0.05  # lets a waiting mail operation have the connection
TRIMMED = 10_000  # with fewer messages than this, none were dropped to save space
MAX_DOWNLOAD = 60 * 1024 * 1024
SKIPPED = ("spam", "trash", "drafts")
VIRTUAL = ("starred", "important")  # show mail that is also somewhere else

TABLES = (
    """CREATE TABLE IF NOT EXISTS shelf (
        folder TEXT, uid INTEGER, validity TEXT, data TEXT, PRIMARY KEY (folder, uid)
    )""",
    """CREATE TABLE IF NOT EXISTS shelf_reach (
        folder TEXT PRIMARY KEY, validity TEXT, low INTEGER, high INTEGER,
        oldest REAL, older INTEGER, total INTEGER, at REAL
    )""",
)


@dataclass
class Reach:
    """The unbroken run of messages in a folder that the server was asked about."""

    folder: str
    validity: str
    low: int = 0
    high: int = 0
    oldest: float = 0
    older: int = 0  # how many messages are left before it
    total: int = 0
    at: float = 0


def _tables(conn) -> None:
    for statement in TABLES:
        conn.execute(statement)


# --- in the store ---


@guarded(lambda: None)
def _write(store, conn, folder: str, validity: str, rows: list[tuple[Summary, list[File]]]) -> None:
    _tables(conn)
    conn.executemany(
        "INSERT OR REPLACE INTO shelf VALUES (?, ?, ?, ?)",
        [(folder, m.uid, validity, dumps((m, files))) for m, files in rows],
    )


@guarded(list)
def _read(store, conn) -> list[tuple[Folder, Summary, list[File]]]:
    """Everything known, without messages that have left their folder since."""
    _tables(conn)
    count, oldest = conn.execute("SELECT count(*), min(date) FROM messages").fetchone()
    found, gone = [], []
    for folder, label, role, uid, data, valid, known, unread, starred in conn.execute(
        "SELECT h.folder, coalesce(f.label, h.folder), coalesce(f.role, ''), h.uid, h.data,"
        " s.validity = h.validity, m.id, m.unread, m.starred FROM shelf h"
        " LEFT JOIN synced s ON s.folder = h.folder LEFT JOIN folders f ON f.name = h.folder"
        " LEFT JOIN messages m ON m.folder = h.folder AND m.uid = h.uid"
    ):
        message, files = loads(data)
        trimmed = count >= TRIMMED and message.date.timestamp() < oldest
        if not valid or known is None and not trimmed:
            gone.append((folder, uid))
        elif files and role not in SKIPPED:
            if known is not None:
                message.unread, message.starred = bool(unread), bool(starred)
            found.append((Folder(folder, label, role), message, files))
    conn.executemany("DELETE FROM shelf WHERE folder = ? AND uid = ?", gone)
    return found


@guarded(set)
def _known_uids(store, conn, folder: str, validity: str) -> set[int]:
    _tables(conn)
    return {uid for (uid,) in conn.execute(
        "SELECT uid FROM shelf WHERE folder = ? AND validity = ?", (folder, validity)
    )}


@guarded(list)
def _unread(store, conn) -> list[tuple[str, int]]:
    """Saved messages with attachments that haven't been looked at."""
    _tables(conn)
    return conn.execute(
        "SELECT m.folder, m.uid FROM messages m"
        " JOIN bodies b ON b.folder = m.folder AND b.uid = m.uid AND NOT b.partial"
        " LEFT JOIN folders f ON f.name = m.folder"
        " LEFT JOIN synced s ON s.folder = m.folder"
        " LEFT JOIN shelf h ON h.folder = m.folder AND h.uid = m.uid AND h.validity = s.validity"
        f" WHERE m.attachments = 1 AND h.uid IS NULL AND coalesce(f.role, '') NOT IN {SKIPPED}"
        " ORDER BY m.date DESC"
    ).fetchall()


@guarded(lambda: None)
def _saved(store, conn, folder: str, uid: int) -> tuple[bytes, Summary | None] | None:
    row = conn.execute(
        "SELECT b.data, m.data, m.unread, m.starred FROM bodies b"
        " LEFT JOIN messages m ON m.folder = b.folder AND m.uid = b.uid"
        " WHERE b.folder = ? AND b.uid = ? AND NOT b.partial", (folder, uid),
    ).fetchone()
    if not row:
        return None
    return loads(zlib.decompress(row[0])).raw, store._summary(*row[1:]) if row[1] else None


@guarded(list)
def _empty(store, conn, places: list[tuple[str, int]]) -> list[tuple]:
    """Say that these messages have no files, and return what was known about them."""
    _tables(conn)
    rows = []
    for place in places:
        rows += conn.execute("SELECT * FROM shelf WHERE folder = ? AND uid = ?", place).fetchall()
    for folder, uid, validity, data in rows:
        # Without a row, the saved message would be read again.
        conn.execute(
            "UPDATE shelf SET data = ? WHERE folder = ? AND uid = ?", (dumps((loads(data)[0], [])), folder, uid)
        )
    return rows


@guarded(lambda: None)
def _restore(store, conn, rows: list[tuple]) -> None:
    _tables(conn)
    conn.executemany("INSERT OR REPLACE INTO shelf VALUES (?, ?, ?, ?)", rows)


@guarded(dict)
def _reaches(store, conn) -> dict[str, Reach]:
    _tables(conn)
    return {row[0]: Reach(*row) for row in conn.execute("SELECT * FROM shelf_reach")}


@guarded(lambda: None)
def _write_reach(store, conn, reach: Reach) -> None:
    _tables(conn)
    conn.execute("INSERT OR REPLACE INTO shelf_reach VALUES (?, ?, ?, ?, ?, ?, ?, ?)", astuple(reach))


# --- one account's files ---


def folders_to_look_in(folders: list[Folder]) -> list[Folder]:
    """All Mail holds everything. Without it, every folder has to be looked at."""
    every = [f for f in folders if f.role == "all"]
    return every or [f for f in folders if f.role not in (*SKIPPED, *VIRTUAL)]


class Shelf:
    """Works from any thread. `client` is a CachedClient."""

    def __init__(self, client) -> None:
        self.client = client
        self.rows: dict[tuple[str, int], tuple[Folder, Summary, list[File]]] = {}  # without a store
        self.reaches: dict[str, Reach] = {}
        self.fetched: list[tuple[tuple, bytes]] = []  # the last few downloads

    @property
    def store(self):
        return self.client.store

    def _put(self, folder: Folder, validity: str, rows: list[tuple[Summary, list[File]]]) -> None:
        if self.store.closed:
            self.rows |= {(folder.name, m.uid): (folder, m, files) for m, files in rows}
        else:
            _write(self.store, folder.name, validity, rows)

    def entries(self) -> list[Entry]:
        """Every known file once, even if its message is in several folders."""
        rows = [r for r in self.rows.values() if r[2]] if self.store.closed else _read(self.store)
        rows.sort(key=lambda r: r[0].role != "inbox")
        found: dict[tuple, Entry] = {}
        gmail = self.client.account.provider_id == "gmail"
        for folder, message, files in rows:
            place = (folder.name, message.uid)
            same = (message.thread_key, message.date, message.sender, message.subject) if gmail else place
            for file in files:
                entry = found.setdefault(
                    (same, file.section, file.name), Entry(file, message, folder, self.client)
                )
                entry.copies.append(place)
                if file.digest and not entry.file.digest:
                    entry.file = file
        return list(found.values())

    # --- saved mail ---

    def read_saved(self, stopped: threading.Event) -> bool:
        """Look at a few saved messages. Returns whether there are more."""
        waiting = _unread(self.store)
        for folder, uid in waiting[:BATCH]:
            if stopped.is_set():
                return False
            raw, message = _saved(self.store, folder, uid) or (b"", None)
            if message:
                try:
                    files = files_in(raw)
                except Exception:  # mail can hold anything
                    files = []
                _write(self.store, folder, self.store.validity(folder), [(message, files)])
        # If nothing could be written, the same ones would come back for ever.
        return len(waiting) > BATCH and _unread(self.store)[:1] != waiting[:1]

    # --- the server ---

    def _known(self) -> dict[str, Reach]:
        return self.reaches if self.store.closed else _reaches(self.store)

    def reach(self) -> list[Reach]:
        """How far each folder was looked at. Empty if the server wasn't asked yet."""
        return list(self._known().values())

    def look_back(
        self, budget: int, progress: Callable[[int, int], None], stopped: threading.Event
    ) -> None:
        """Ask the server about new messages, and about `budget` older ones in each folder.

        Everything is noted page by page, so stopping loses nothing.
        """
        folders = folders_to_look_in(self.client.folders())
        left = {f.name: budget for f in folders}
        done = 0
        for folder in folders:
            newer = True
            while not stopped.is_set():
                size = min(PAGE, left[folder.name])
                count, reach = self.client._for_user(
                    lambda: self.client._call(self._page, folder, size, newer)
                )
                if newer and count:  # there may be more of it
                    done += count
                    progress(done, done + sum(left.values()))
                    time.sleep(PAUSE)
                    continue
                if newer:
                    newer = False
                    left[folder.name] = min(budget, reach.older)
                    continue
                done += count
                left[folder.name] = min(left[folder.name] - count, reach.older)
                progress(done, done + sum(left.values()))
                if not count or left[folder.name] <= 0:
                    break
                time.sleep(PAUSE)

    def _page(self, folder: Folder, size: int, newer: bool) -> tuple[int, Reach]:
        """One step of look_back: mail that came since the last time, or else older mail."""
        mail = self.client.inner

        def action(conn):
            total = mail._select(conn, folder.name, fresh=True)
            validity = mail.validity(folder.name)
            reach = self._known().get(folder.name)
            if reach is None or reach.validity != validity:
                reach = Reach(folder.name, validity, older=total)
            reach.total, reach.at = total, time.time()
            if newer:
                uids = self._newer(mail, conn, reach.high) if reach.high else []
                return self._take(mail, conn.uid("FETCH", uid_set(uids), _items(mail))) if uids else [], reach
            end = self._before(mail, conn, reach.low) if reach.low else total
            reach.older = max(0, end - size)
            if end <= 0 or size <= 0:
                return [], reach
            return self._take(mail, conn.fetch(f"{reach.older + 1}:{end}", _items(mail))), reach

        rows, reach = mail._run(action)
        if rows:
            uids = [m.uid for m, _ in rows]
            if not newer:
                reach.low = min(uids)
                reach.oldest = min(m.date.timestamp() for m, _ in rows)
            reach.high = max(reach.high, *uids)
        with_files = [(m, files) for m, files in rows if files]
        if with_files:
            self.store.save_found(folder.name, reach.validity, [m for m, _ in with_files])
            # What a saved message said about its files is more exact.
            known = _known_uids(self.store, folder.name, reach.validity)
            self._put(folder, reach.validity, [r for r in with_files if r[0].uid not in known])
        if self.store.closed:
            self.reaches[folder.name] = reach
        else:
            _write_reach(self.store, reach)
        return len(rows), reach

    @staticmethod
    def _newer(mail, conn, high: int) -> list[int]:
        """The oldest of the messages that came later, so that no gap can be left."""
        found = structure.answers(mail._ok(conn.uid("FETCH", f"{high + 1}:*", "(UID)")))
        # The last message always answers, even if it isn't newer.
        return sorted(uid for _, a in found if (uid := _number(a, "UID")) > high)[:PAGE]

    @staticmethod
    def _before(mail, conn, uid: int) -> int:
        """How many messages come before this one in the folder."""
        found = structure.answers(mail._ok(conn.uid("FETCH", str(uid), "(UID)")))
        if places := [n for n, a in found if _number(a, "UID") == uid]:
            return places[0] - 1
        # It's gone, so find the one that comes before it.
        found = structure.answers(mail._ok(conn.uid("FETCH", f"1:{uid}", "(UID)")))
        return max((n for n, a in found if 0 < _number(a, "UID") < uid), default=0)

    @staticmethod
    def _take(mail, response: tuple) -> list[tuple[Summary, list[File]]]:
        rows = []
        for _, answer in structure.answers(mail._ok(response)):
            headers = answer.get("BODY")
            if uid := _number(answer, "UID"):
                flags = b" ".join(f for f in answer.get("FLAGS") or [] if isinstance(f, bytes))
                thread = answer.get("X-GM-THRID")
                # The same line a plain list gives, so that both are read alike.
                meta = b'UID %d FLAGS (%s) INTERNALDATE "%s"' % (uid, flags, _bytes(answer.get("INTERNALDATE")))
                if thread:
                    meta += b" X-GM-THRID " + _bytes(thread)
                message = mail._summary(meta, _bytes(headers))
                rows.append((message, structure.files_of(answer.get("BODYSTRUCTURE"))))
        return rows

    # --- one file ---

    def saved_content(self, entry: Entry) -> bytes | None:
        """What's in the file, if that can be told without the server."""
        for key, data in self.fetched:
            if key == entry.key:
                return data
        for folder, uid in entry.copies:
            if saved := _saved(self.store, folder, uid):
                return content_at(saved[0], entry.file.section)
        return None

    def content(self, entry: Entry) -> bytes:
        """What's in the file. Downloads only that part of the message."""
        data = self.saved_content(entry)
        if data is None:
            data = self.client._for_user(lambda: self.client._call(self._download, entry))
            self.fetched = [(entry.key, data), *self.fetched[:2]]
        return data

    def _download(self, entry: Entry) -> bytes:
        if entry.file.encoded > MAX_DOWNLOAD:
            raise MailError(f"{entry.file.name} is too large to open here.")
        mail, folder = self.client.inner, entry.folder.name
        mail.expect_validity(folder, self.store.validity(folder))

        def action(conn):
            mail._select(conn, folder)
            return mail._ok(conn.uid(
                "FETCH", str(entry.message.uid), f"(UID BODY.PEEK[{entry.file.section}])"
            ))

        found = [a for _, a in structure.answers(mail._run(action)) if _number(a, "UID") == entry.message.uid]
        if not found:
            raise MailError("The message with this file is no longer in the folder.")
        return decode(_bytes(found[0].get("BODY")), entry.file.encoding)

    # --- moving away ---

    def drop(self, entries: list[Entry]) -> Callable[[], None]:
        """Take messages off the shelf. Returns a function that puts them back."""
        places = [place for entry in entries for place in entry.copies]
        if self.store.closed:
            gone = {place: self.rows.pop(place) for place in places if place in self.rows}
            return lambda: self.rows.update(gone)
        rows = _empty(self.store, places)
        return lambda: _restore(self.store, rows)


def _items(mail) -> str:
    extra = " X-GM-THRID" if mail._gmail else ""
    return f"(UID FLAGS INTERNALDATE{extra} BODYSTRUCTURE BODY.PEEK[HEADER.FIELDS ({HEADERS})])"


def _bytes(value) -> bytes:
    return value if isinstance(value, bytes) else b""


def _number(answer: dict, name: str) -> int:
    value = _bytes(answer.get(name))
    return int(value) if value.isdigit() else 0


def decode(data: bytes, encoding: str) -> bytes:
    if encoding == "base64":
        try:
            return binascii.a2b_base64(data)
        except binascii.Error:  # cut off, or with stray characters
            kept = bytes(c for c in data if chr(c).isalnum() and c < 128 or c in b"+/")
            return binascii.a2b_base64(kept[:len(kept) // 4 * 4])
    if encoding == "quoted-printable":
        return quopri.decodestring(data)
    return data


def coverage(shelves: list[Shelf]) -> str:
    """How far back the server was asked, in words. Never claims more than was done."""
    reaches = [r for shelf in shelves for r in shelf.reach()]
    if not any(r.low or not r.older for r in reaches):
        return ""
    total, older = sum(r.total for r in reaches), sum(r.older for r in reaches)
    missing = any(not shelf.reach() for shelf in shelves)
    text = f"Looked at {f'{total - older:,} of' if older else 'all'} {total:,} messages"
    if older and all(r.oldest for r in reaches if r.older):
        since = datetime.fromtimestamp(max(r.oldest for r in reaches if r.older))
        text += f", back to {since:%b} {since.day}, {since.year}"
    return text + (". Not every account was looked at" if missing else "")
