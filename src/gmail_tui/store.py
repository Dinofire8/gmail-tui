"""Mail saved on this computer: one SQLite file for each account."""

import base64
import dataclasses
import functools
import hashlib
import importlib
import json
import os
import re
import sqlite3
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

from gmail_tui import config, jsonfile
from gmail_tui.models import Attachment, Email, Summary
from gmail_tui.search import Query, Term

VERSION = 1
MB = 1024 * 1024
MAX_ROWS = 50_000
MAX_INDEXED = 50_000  # characters of one message
LARGE_MESSAGE = 10 * MB  # above this, attachments aren't kept
MARK, UNMARK = "\x01", "\x02"  # around matches; clean() removes both from mail
CORRUPT = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
TABLES = {"folders", "synced", "messages", "bodies", "threads", "docs"}

SCHEMA = """
CREATE TABLE folders (name TEXT PRIMARY KEY, label TEXT, role TEXT, position INTEGER);
CREATE TABLE synced (folder TEXT PRIMARY KEY, validity TEXT, at REAL);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY, folder TEXT, uid INTEGER, date REAL, thread TEXT, sender TEXT,
    unread INTEGER, starred INTEGER, attachments INTEGER, data TEXT, UNIQUE (folder, uid)
);
CREATE INDEX by_date ON messages (date);
CREATE INDEX by_thread ON messages (thread);
CREATE TABLE bodies (
    folder TEXT, uid INTEGER, used REAL, size INTEGER, partial INTEGER, data BLOB,
    PRIMARY KEY (folder, uid)
);
CREATE INDEX by_use ON bodies (used);
CREATE TABLE threads (
    folder TEXT, thread TEXT, uids TEXT, omitted INTEGER, PRIMARY KEY (folder, thread)
);
CREATE TRIGGER message_gone AFTER DELETE ON messages BEGIN
    DELETE FROM docs WHERE rowid = old.id;
    DELETE FROM bodies WHERE folder = old.folder AND uid = old.uid;
END;
CREATE TRIGGER body_gone AFTER DELETE ON bodies BEGIN
    UPDATE docs SET body = '' WHERE rowid =
        (SELECT id FROM messages WHERE folder = old.folder AND uid = old.uid);
END;
"""
FTS_DOCS = """CREATE VIRTUAL TABLE docs USING fts5(
    sender, recipient, subject, body, tokenize = 'unicode61 remove_diacritics 2', prefix = '2 3'
)"""
PLAIN_DOCS = "CREATE TABLE docs (sender TEXT, recipient TEXT, subject TEXT, body TEXT)"


@dataclasses.dataclass
class Hit:
    """A search result. Matches in the texts are between MARK and UNMARK."""

    folder: str
    label: str
    role: str
    summary: Summary
    sender: str
    recipient: str
    subject: str
    snippet: str = ""
    attachment: bool = False
    from_server: bool = False

    @property
    def key(self) -> tuple:
        """The same for copies of one message, such as in Inbox and All Mail."""
        s = self.summary
        return s.thread_key, s.date, s.sender, s.subject


# --- turning dataclasses into JSON and back ---


def _pack(value):
    if dataclasses.is_dataclass(value):
        kind = type(value)
        fields = {f.name: _pack(getattr(value, f.name)) for f in dataclasses.fields(value) if f.init}
        return {"$": "object", "type": f"{kind.__module__}:{kind.__qualname__}", "value": fields}
    if isinstance(value, bytes):
        return {"$": "bytes", "value": base64.b64encode(value).decode()}
    if isinstance(value, datetime):
        return {"$": "datetime", "value": value.isoformat()}
    if isinstance(value, tuple):
        return {"$": "tuple", "value": [_pack(v) for v in value]}
    if isinstance(value, dict):
        return {"$": "dict", "value": [[_pack(k), _pack(v)] for k, v in value.items()]}
    if isinstance(value, list):
        return [_pack(v) for v in value]
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise TypeError(f"Can't save a {type(value).__name__}")


def _unpack(value):
    if isinstance(value, list):
        return [_unpack(v) for v in value]
    if not isinstance(value, dict):
        return value
    kind, inner = value["$"], value["value"]
    if kind == "bytes":
        return base64.b64decode(inner)
    if kind == "datetime":
        return datetime.fromisoformat(inner)
    if kind == "tuple":
        return tuple(_unpack(v) for v in inner)
    if kind == "dict":
        return {_unpack(k): _unpack(v) for k, v in inner}
    module, _, name = value["type"].partition(":")
    if not module.startswith("gmail_tui."):
        raise ValueError(f"Unexpected type {value['type']}")
    cls = getattr(importlib.import_module(module), name)
    if not dataclasses.is_dataclass(cls):
        raise ValueError(f"Unexpected type {value['type']}")
    known = {f.name for f in dataclasses.fields(cls) if f.init}
    return cls(**{k: _unpack(v) for k, v in inner.items() if k in known})


def dumps(value) -> str:
    return json.dumps(_pack(value), separators=(",", ":"))


def loads(text: str | bytes):
    return _unpack(json.loads(text))


def _load_email(data: bytes) -> Email:
    saved = loads(zlib.decompress(data))
    return Email.from_bytes(saved.raw, saved.uid) if saved.raw else saved


def _shape() -> int:
    """Changes when an app update adds fields that saved mail would be missing."""
    names = [
        f"{cls.__name__}.{f.name}:{f.type}"
        for cls in (Summary, Email, Attachment) for f in dataclasses.fields(cls)
    ]
    return zlib.crc32(" ".join([str(VERSION), *names]).encode()) & 0x7FFFFFFF


# --- matching ---


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _needs_scan(term: Term) -> bool:
    """Text the word index can't find: symbols only, or scripts without spaces."""
    return not any(c.isalnum() for c in term.text) or any(ord(c) >= 0x2E80 for c in term.text)


def match_expression(terms: list[Term]) -> str:
    """An FTS5 expression. Everything typed ends up inside quotes, so none of it is syntax."""
    parts = []
    for term in terms:
        text = '"' + term.text.replace('"', '""').replace("\0", " ") + '"'
        star = "" if term.exact else "*"
        parts.append(f"{term.column} : {text}{star}" if term.column else f"{text}{star}")
    return " AND ".join(parts)


def mark(text: str, terms: list[Term], column: str) -> str:
    """Mark matches in text that the word index didn't mark itself."""
    words = [re.escape(t.text) for t in terms if t.column in ("", column) and t.text.strip()]
    if not words or MARK in text:
        return text
    pattern = "|".join(sorted(words, key=len, reverse=True))
    return re.sub(pattern, lambda m: f"{MARK}{m[0]}{UNMARK}", text, flags=re.IGNORECASE)


def snippet(text: str, terms: list[Term], width: int = 160) -> str:
    """The part of a long text around its first match."""
    flat = " ".join(text[:MAX_INDEXED].split())
    marked = mark(flat, terms, "body")
    at = marked.find(MARK)
    start = max(0, at - width // 4)
    if start:
        start = marked.find(" ", start, at) + 1 or start
    piece = marked[start:start + width]
    if piece.rfind(MARK) > piece.rfind(UNMARK):
        piece += UNMARK
    return ("…" if start else "") + piece


# --- the store ---


class Damaged(sqlite3.DatabaseError):
    sqlite_errorcode = sqlite3.SQLITE_CORRUPT


def folder_path() -> Path:
    return config.CONFIG_DIR / "cache"


def store_path(email: str) -> Path:
    name = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:24]
    return folder_path() / f"{name}.db"


def _files(path: Path) -> list[Path]:
    return [path.with_name(path.name + end) for end in ("", "-wal", "-shm", "-journal")]


def guarded(default):
    """Run with the database open. Saved mail is a convenience, so a failure
    returns default() instead of getting in the way of reading mail."""

    def decorate(function):
        @functools.wraps(function)
        def wrapper(self, *args, **kwargs):
            with self._lock:
                for attempt in range(2):
                    try:
                        conn = self._open()
                        if conn is None:
                            break
                        with conn:
                            return function(self, conn, *args, **kwargs)
                    except sqlite3.Error as error:
                        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
                        if code not in CORRUPT or attempt:
                            break
                        self._discard(keep=True)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, zlib.error):
                        break
            return default()

        return wrapper

    return decorate


class Store:
    """Safe to use from any thread. Once closed it is empty and saves nothing."""

    def __init__(self, path: Path, max_mb: int = 200) -> None:
        self.path = path
        self.max_bytes = max_mb * MB
        self.fts = True
        self._conn: sqlite3.Connection | None = None
        self.closed = False
        self._lock = threading.RLock()

    # --- opening ---

    def _open(self) -> sqlite3.Connection | None:
        if self.closed or self._conn is not None:
            return self._conn
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        # SQLite gives its -wal and -shm files the permissions of this one.
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(self.path, 0o600)
        conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        try:
            self._prepare(conn)
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        return conn

    def _prepare(self, conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")  # only works before the first table
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute(f"PRAGMA journal_size_limit = {4 * MB}")
        shape = _shape()
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] != shape:
                self._create(conn, shape)
            found = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
            if not TABLES <= found.keys():
                raise Damaged("Some tables are missing")
            self.fts = "fts5" in found["docs"]
            conn.execute("SELECT rowid FROM docs LIMIT 1").fetchone()

    def _create(self, conn: sqlite3.Connection, shape: int) -> None:
        old = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'docs_%' ORDER BY name = 'docs'"
        ).fetchall()
        for (name,) in old:
            conn.execute(f'DROP TABLE "{name}"')
        try:
            conn.execute(FTS_DOCS)
        except sqlite3.OperationalError:
            conn.execute(PLAIN_DOCS)
        statement = ""
        for line in SCHEMA.splitlines():
            statement += line + "\n"
            if sqlite3.complete_statement(statement):
                conn.execute(statement)
                statement = ""
        conn.execute(f"PRAGMA user_version = {shape}")

    def _discard(self, keep: bool = False) -> None:
        """Start over with an empty file. One damaged copy can be kept."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        kept = self.path.with_name(self.path.name + ".bak")
        if keep and self.path.exists():
            os.replace(self.path, kept)
            jsonfile.notices.append(
                f"{jsonfile.CONTENTS['cache']} can't be read, so it's saved again from the server. "
                f"The old file is {kept}"
            )
        for path in _files(self.path):
            path.unlink(missing_ok=True)
        if not keep:
            kept.unlink(missing_ok=True)

    def close(self, delete: bool = False) -> None:
        with self._lock:
            self.closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            if delete:
                self._discard()

    # --- folders and lists ---

    @guarded(list)
    def folders(self, conn) -> list[tuple[str, str, str]]:
        return conn.execute("SELECT name, label, role FROM folders ORDER BY position").fetchall()

    @guarded(lambda: None)
    def save_folders(self, conn, folders: list[tuple[str, str, str]]) -> None:
        conn.execute("DELETE FROM folders")
        conn.executemany(
            "INSERT INTO folders VALUES (?, ?, ?, ?)",
            [(*folder, position) for position, folder in enumerate(folders)],
        )
        names = {name for name, _, _ in folders}
        for (name,) in conn.execute("SELECT DISTINCT folder FROM messages").fetchall():
            if name not in names:
                self._forget_folder(conn, name)

    def _forget_folder(self, conn, folder: str) -> None:
        for table in ("messages", "bodies", "threads", "synced"):
            conn.execute(f"DELETE FROM {table} WHERE folder = ?", (folder,))

    def _check_validity(self, conn, folder: str, validity: str) -> None:
        """Forget the folder if its UIDs mean something else now."""
        row = conn.execute("SELECT validity FROM synced WHERE folder = ?", (folder,)).fetchone()
        if row and row[0] != validity:
            self._forget_folder(conn, folder)

    @guarded(lambda: None)
    def save_list(
        self, conn, folder: str, validity: str, found: list[Summary], start: bool, more: bool
    ) -> None:
        """Save an unbroken run of a folder's messages, dropping any that are gone from it."""
        self._check_validity(conn, folder, validity)
        uids = {m.uid for m in found}
        low, high = min(uids, default=0), max(uids, default=0)
        if found or start:
            saved = conn.execute(
                "SELECT id, uid FROM messages WHERE folder = ? AND (uid >= ? OR ?) AND (uid <= ? OR ?)",
                (folder, low, not more, high, start),
            ).fetchall()
            conn.executemany(
                "DELETE FROM messages WHERE id = ?", [(i,) for i, uid in saved if uid not in uids]
            )
        self._save_rows(conn, folder, found)
        if start:
            conn.execute("INSERT OR REPLACE INTO synced VALUES (?, ?, ?)", (folder, validity, time.time()))
        self._trim(conn)

    @guarded(lambda: None)
    def save_found(self, conn, folder: str, validity: str, found: list[Summary]) -> None:
        """Save scattered messages, such as search results."""
        self._check_validity(conn, folder, validity)
        conn.execute("INSERT OR IGNORE INTO synced VALUES (?, ?, NULL)", (folder, validity))
        self._save_rows(conn, folder, found)

    def _save_rows(self, conn, folder: str, found: list[Summary]) -> None:
        known = dict(conn.execute("SELECT uid, id FROM messages WHERE folder = ?", (folder,)))
        for m in found:
            data = dumps(m)
            if m.uid in known:
                conn.execute(
                    "UPDATE messages SET unread = ?, starred = ?, data = ? WHERE id = ?",
                    (m.unread, m.starred, data, known[m.uid]),
                )
                continue
            row = conn.execute(
                "INSERT INTO messages (folder, uid, date, thread, sender, unread, starred, data)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (folder, m.uid, m.date.timestamp(), m.thread_key, m.sender, m.unread, m.starred, data),
            ).lastrowid
            conn.execute(
                "INSERT INTO docs (rowid, sender, recipient, subject, body) VALUES (?, ?, ?, ?, '')",
                (row, m.sender, m.to, m.subject),
            )
            body = conn.execute(
                "SELECT data FROM bodies WHERE folder = ? AND uid = ?", (folder, m.uid)
            ).fetchone()
            if body:
                self._index_body(conn, folder, m.uid, _load_email(body[0]))

    @staticmethod
    def _summary(data: str, unread: int, starred: int) -> Summary:
        summary = loads(data)
        summary.unread, summary.starred = bool(unread), bool(starred)
        return summary

    @guarded(lambda: None)
    def read_list(
        self, conn, folder: str, limit: int, offset: int = 0
    ) -> tuple[list[Summary], bool, datetime, str] | None:
        """Newest messages, whether there are more, when they were saved, and the validity."""
        state = conn.execute(
            "SELECT validity, at FROM synced WHERE folder = ? AND at IS NOT NULL", (folder,)
        ).fetchone()
        if not state:
            return None
        rows = conn.execute(
            "SELECT data, unread, starred FROM messages WHERE folder = ?"
            " ORDER BY uid DESC LIMIT ? OFFSET ?", (folder, limit + 1, offset),
        ).fetchall()
        found = [self._summary(*row) for row in rows[:limit]]
        return found, len(rows) > limit, datetime.fromtimestamp(state[1]), state[0]

    @guarded(str)
    def validity(self, conn, folder: str) -> str:
        row = conn.execute("SELECT validity FROM synced WHERE folder = ?", (folder,)).fetchone()
        return row[0] if row else ""

    @guarded(list)
    def conversation(self, conn, folder: str, thread_key: str) -> list[Summary]:
        rows = conn.execute(
            "SELECT data, unread, starred FROM messages WHERE folder = ? AND thread = ?"
            " ORDER BY date DESC, uid DESC", (folder, thread_key),
        )
        return [self._summary(*row) for row in rows]

    # --- messages ---

    @guarded(lambda: None)
    def save_thread(
        self, conn, folder: str, validity: str, thread_key: str, emails: list[Email], omitted: int
    ) -> None:
        self._check_validity(conn, folder, validity)
        conn.execute("INSERT OR IGNORE INTO synced VALUES (?, ?, NULL)", (folder, validity))
        for email in emails:
            partial = sum(len(a.data) for a in email.attachments) > min(LARGE_MESSAGE, self.max_bytes // 10)
            kept = email
            if partial:
                names = ", ".join(a.filename for a in email.attachments)
                note = f"[Too large to save for offline reading: {names}]"
                kept = dataclasses.replace(
                    email, attachments=[], body=f"{note}\n\n{email.body}", marks=[], raw=b""
                )
            elif email.raw:  # everything else is read from it again
                kept = Email(uid=email.uid, raw=email.raw)
            data = zlib.compress(dumps(kept).encode(), 6)
            conn.execute(
                "INSERT OR REPLACE INTO bodies VALUES (?, ?, ?, ?, ?, ?)",
                (folder, email.uid, time.time(), len(data) + 2 * len(email.body), partial, data),
            )
            self._index_body(conn, folder, email.uid, email)
        conn.execute(
            "INSERT OR REPLACE INTO threads VALUES (?, ?, ?, ?)",
            (folder, thread_key, json.dumps([e.uid for e in emails]), omitted),
        )
        self._trim(conn)

    def _index_body(self, conn, folder: str, uid: int, email: Email) -> None:
        row = conn.execute(
            "SELECT id FROM messages WHERE folder = ? AND uid = ?", (folder, uid)
        ).fetchone()
        if row:
            conn.execute("UPDATE docs SET body = ? WHERE rowid = ?", (email.body[:MAX_INDEXED], row[0]))
            conn.execute(
                "UPDATE messages SET attachments = ? WHERE id = ?", (bool(email.attachments), row[0])
            )

    @guarded(lambda: None)
    def read_thread(
        self, conn, folder: str, uids: list[int], thread_key: str, partial: bool = False
    ) -> tuple[list[Email], int] | None:
        """A saved conversation, or None if any of it is missing.

        With partial, for when there is no connection, the newest message is enough.
        """
        row = conn.execute(
            "SELECT uids, omitted FROM threads WHERE folder = ? AND thread = ?", (folder, thread_key)
        ).fetchone()
        whole = json.loads(row[0]) if row else []
        wanted = sorted({*uids, *whole}, reverse=True)
        emails = []
        for uid in wanted:
            body = conn.execute(
                "SELECT data, partial FROM bodies WHERE folder = ? AND uid = ?", (folder, uid)
            ).fetchone()
            if body and (partial or not body[1]):
                emails.append(_load_email(body[0]))
        complete = row is not None and set(uids) <= set(whole) and len(emails) == len(wanted)
        newest = max(uids) in {e.uid for e in emails}
        if not (complete or partial and newest):
            return None
        conn.executemany(
            "UPDATE bodies SET used = ? WHERE folder = ? AND uid = ?",
            [(time.time(), folder, e.uid) for e in emails],
        )
        return emails, (row[1] if row else 0) + len(wanted) - len(emails)

    @guarded(lambda: False)
    def has_thread(self, conn, folder: str, uids: list[int], thread_key: str) -> bool:
        row = conn.execute(
            "SELECT uids FROM threads WHERE folder = ? AND thread = ?", (folder, thread_key)
        ).fetchone()
        whole = json.loads(row[0]) if row else []
        return set(uids) <= set(whole) and all(
            conn.execute("SELECT 1 FROM bodies WHERE folder = ? AND uid = ?", (folder, uid)).fetchone()
            for uid in whole
        )

    # --- changes ---

    def _targets(self, conn, folder: str, uids: list[int], thread_key: str, copies: bool) -> list[int]:
        """Row ids a change applies to. On Gmail (thread keys are numbers) that is the
        whole conversation, and with `copies` the same messages under other labels."""
        gmail = thread_key.isdigit()
        rows = {
            i for uid in uids
            for (i,) in conn.execute("SELECT id FROM messages WHERE folder = ? AND uid = ?", (folder, uid))
        }
        if gmail:
            rows |= {i for (i,) in conn.execute(
                "SELECT id FROM messages WHERE folder = ? AND thread = ?", (folder, thread_key)
            )}
        if gmail and copies:
            for row in list(rows):
                rows |= {i for (i,) in conn.execute(
                    "SELECT m.id FROM messages m JOIN messages o ON o.id = ? AND m.thread = o.thread"
                    " AND m.date = o.date AND m.sender = o.sender", (row,),
                )}
        return list(rows)

    @guarded(lambda: None)
    def set_flag(self, conn, folder: str, uids: list[int], thread_key: str, flag: str, on: bool) -> None:
        column, value = ("unread", not on) if flag == "\\Seen" else ("starred", on)
        if flag in ("\\Seen", "\\Flagged"):
            conn.executemany(
                f"UPDATE messages SET {column} = ? WHERE id = ?",
                [(value, i) for i in self._targets(conn, folder, uids, thread_key, True)],
            )

    @guarded(lambda: None)
    def remove(self, conn, folder: str, uids: list[int], thread_key: str, copies: bool = False) -> None:
        rows = self._targets(conn, folder, uids, thread_key, copies)
        conn.executemany("DELETE FROM messages WHERE id = ?", [(i,) for i in rows])
        where = (folder, thread_key)
        row = conn.execute("SELECT uids FROM threads WHERE folder = ? AND thread = ?", where).fetchone()
        gone = {*uids, *(json.loads(row[0]) if row and thread_key.isdigit() else ())}
        conn.executemany("DELETE FROM bodies WHERE folder = ? AND uid = ?", [(folder, u) for u in gone])
        conn.execute("DELETE FROM threads WHERE folder = ? AND thread = ?", where)

    # --- size ---

    def _trim(self, conn) -> None:
        """Make room by dropping the message texts opened longest ago, then the oldest rows."""
        pages, free, size = (
            conn.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("page_count", "freelist_count", "page_size")
        )
        rows = conn.execute("SELECT count(*) FROM messages").fetchone()[0]
        excess = (pages - free) * size - self.max_bytes
        if excess <= 0 and rows <= MAX_ROWS:
            return
        extra = max(0, rows - MAX_ROWS)
        if excess > 0:
            need = excess + self.max_bytes // 10
            for folder, uid, length in conn.execute(
                "SELECT folder, uid, size FROM bodies ORDER BY used"
            ).fetchall():
                conn.execute("DELETE FROM bodies WHERE folder = ? AND uid = ?", (folder, uid))
                need -= length
                if need <= 0:
                    break
            else:
                extra = max(extra, rows // 5)
        conn.execute(
            "DELETE FROM messages WHERE id IN (SELECT id FROM messages ORDER BY date LIMIT ?)", (extra,)
        )
        if self.fts:
            conn.execute("INSERT INTO docs (docs) VALUES ('optimize')")
        conn.execute("PRAGMA incremental_vacuum").fetchall()

    # --- searching ---

    @guarded(lambda: (0, 0))
    def counts(self, conn) -> tuple[int, int]:
        """How many messages are saved, and how many of them with their text."""
        return conn.execute(
            "SELECT count(*), count(b.uid) FROM messages m"
            " LEFT JOIN bodies b ON b.folder = m.folder AND b.uid = m.uid"
        ).fetchone()

    @guarded(list)
    def search(self, conn, query: Query, limit: int = 100) -> list[Hit]:
        """Newest matches first. Spam and trash only count when asked for with in:."""
        where, values = [], []
        indexed = [t for t in query.terms if self.fts and not _needs_scan(t)]
        for term in query.terms:
            if term not in indexed:
                columns = [term.column] if term.column else ["sender", "recipient", "subject", "body"]
                where.append("(" + " OR ".join(f"docs.{c} LIKE ? ESCAPE '\\'" for c in columns) + ")")
                values += [_like(term.text)] * len(columns)
        if indexed:
            where.append("docs MATCH ?")
            values.append(match_expression(indexed))
        for column, wanted in (("unread", query.unread), ("starred", query.starred)):
            if wanted is not None:
                where.append(f"m.{column} = ?")
                values.append(wanted)
        if query.attachment:
            where.append("m.attachments = 1")
        for sign, day in ((">=", query.after), ("<", query.before)):
            if day:
                where.append(f"m.date {sign} ?")
                values.append(datetime(day.year, day.month, day.day).timestamp())
        if query.folder:
            where.append("(f.role = ? OR coalesce(f.label, m.folder) LIKE ? ESCAPE '\\')")
            values += [query.folder.lower(), _like(query.folder)]
        else:
            where.append("coalesce(f.role, '') NOT IN ('spam', 'trash')")

        # The snippet also shows the start of a message that matched elsewhere.
        texts = "docs.sender, docs.recipient, docs.subject, substr(docs.body, 1, 50000)"
        if indexed:
            marks = f"'{MARK}', '{UNMARK}'"
            texts = ", ".join(f"highlight(docs, {i}, {marks})" for i in range(3))
            texts += f", snippet(docs, 3, {marks}, '…', 24)"
        tables = "docs JOIN messages m ON m.id = docs.rowid LEFT JOIN folders f ON f.name = m.folder"
        order = "ORDER BY m.date DESC, f.role = 'inbox' DESC, f.role = 'all'"
        # Choose the rows first, so that only those get highlighted.
        chosen = conn.execute(
            f"SELECT m.id FROM {tables} WHERE {' AND '.join(where)} {order} LIMIT ?",
            (*values, limit * 3),
        ).fetchall()
        within = f"m.id IN ({','.join(str(i) for (i,) in chosen)})"
        rows = conn.execute(
            "SELECT m.folder, coalesce(f.label, m.folder), coalesce(f.role, ''), m.attachments,"
            f" m.data, m.unread, m.starred, {texts} FROM {tables}"
            f" WHERE {'docs MATCH ? AND ' if indexed else ''}{within} {order}",
            (match_expression(indexed),) if indexed else (),
        )
        hits: dict[tuple, Hit] = {}
        for folder, label, role, attachment, data, unread, starred, sender, to, subject, body in rows:
            hit = Hit(
                folder, label, role, self._summary(data, unread, starred),
                mark(sender, query.terms, "sender"), mark(to, query.terms, "recipient"),
                mark(subject, query.terms, "subject"),
                " ".join(body.split()) if MARK in body else snippet(body, query.terms),
                bool(attachment),
            )
            hits.setdefault(hit.key, hit)
            if len(hits) == limit:
                break
        return list(hits.values())


# --- one store for each account ---

_stores: dict[Path, Store] = {}
_stores_lock = threading.Lock()


def open_store(email: str, max_mb: int = 200) -> Store:
    path = store_path(email)
    with _stores_lock:
        store = _stores.setdefault(path, Store(path, max_mb))
        store.max_bytes = max(1, max_mb) * MB
        return store


def _delete(path: Path) -> None:
    with _stores_lock:
        store = _stores.pop(path, None) or Store(path)
        store.close(delete=True)


def no_store() -> Store:
    store = Store(folder_path() / "none.db")
    store.close()
    return store


def delete_store(email: str) -> None:
    _delete(store_path(email))


def delete_all() -> None:
    kept = (path.with_suffix("") for path in folder_path().glob("*.db.bak"))
    for path in {*_stores, *folder_path().glob("*.db"), *kept}:
        _delete(path)


def total_size() -> int:
    """Bytes on disk for every account."""
    size = 0
    for path in folder_path().glob("*.db*"):
        try:
            size += path.stat().st_size
        except OSError:
            pass  # deleted meanwhile
    return size
