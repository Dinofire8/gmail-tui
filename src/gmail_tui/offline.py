"""A mail client that keeps a copy of what it reads, for speed and for when there's no connection."""

import threading
import time
from collections.abc import Callable
from datetime import datetime

from gmail_tui import search
from gmail_tui.accounts import Account
from gmail_tui.client import CONNECTION_ERRORS, Folder, MailClient, MailError
from gmail_tui.models import Email, Summary, Thread, group_threads
from gmail_tui.search import Query
from gmail_tui.store import Hit, Store

RETRY = 3  # after failing to connect, seconds in which lists don't try again
AHEAD = 15  # how many unread conversations to fetch before they are opened
SMALL = 256 * 1024
SERVER_RESULTS = 50


def when(date: datetime) -> str:
    if date.date() == datetime.now().date():
        return f"{date:%H:%M}"
    return f"{date:%b} {date.day}, {date:%H:%M}"


class CachedClient:
    """Wraps a MailClient. Anything not defined here goes straight to it.

    Server work and saving its result happen under one lock, so an old list can't
    overwrite a newer change. Reading saved mail doesn't wait for that lock.
    With saving turned off the store is a closed one, which is always empty.
    """

    def __init__(self, inner: MailClient, store: Store, fetch_ahead: bool = True) -> None:
        self.inner = inner
        self.store = store
        self.fetch_ahead = fetch_ahead
        self.offline = False
        self.saved_at: datetime | None = None  # age of the list shown while offline
        self._lock = threading.RLock()
        self._failed_at = -float(RETRY)
        self._waiting = 0  # calls made for the user that haven't finished
        self._count_lock = threading.Lock()
        self._changes: list[tuple] = []  # sent, but not confirmed yet
        self._ahead: list[tuple[str, Thread]] = []
        self._folders_checked = False

    def __getattr__(self, name: str):
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    @property
    def account(self) -> Account:
        return self.inner.account

    @account.setter
    def account(self, account: Account) -> None:
        self.inner.account = account

    def _call[T](self, function: Callable[..., T], *args) -> T:
        """Call the server and note whether it could be reached."""
        try:
            result = function(*args)
        except Exception as error:
            self.offline = isinstance(error, CONNECTION_ERRORS) or isinstance(
                error.__cause__, CONNECTION_ERRORS
            )
            if self.offline:
                self._failed_at = time.monotonic()
            raise
        self.offline = False
        return result

    def _for_user[T](self, function: Callable[[], T]) -> T:
        with self._count_lock:
            self._waiting += 1
        try:
            with self._lock:
                return function()
        finally:
            with self._count_lock:
                self._waiting -= 1

    def check(self) -> None:
        self._for_user(lambda: self._call(self.inner.check))

    # --- folders ---

    def folders(self) -> list[Folder]:
        if not self._folders_checked:
            if saved := self.store.folders():
                return [Folder(*row) for row in saved]
        return self._for_user(self._check_folders)

    def _check_folders(self) -> list[Folder]:
        folders = self._call(self.inner.folders)
        if not self._folders_checked:
            self.store.save_folders([(f.name, f.label, f.role) for f in folders])
        self._folders_checked = True
        return folders

    def folder(self, role: str) -> Folder | None:
        return next((f for f in self.folders() if f.role == role), None)

    # --- lists ---

    def saved_list(self, folder: str, limit: int, offset: int = 0) -> tuple[list[Summary], bool] | None:
        """What the list looked like last time, without asking the server."""
        saved = self.store.read_list(folder, limit, offset)
        if saved is None:
            return None
        found, more, self.saved_at, validity = saved
        self.inner.expect_validity(folder, validity)
        return self._with_changes(folder, found), more

    def list_messages(self, folder: str, limit: int, offset: int = 0, query="") -> tuple[list[Summary], bool]:
        def action():
            found, more = self._call(self.inner.list_messages, folder, limit, offset, query)
            validity = self.inner.validity(folder)
            if query:
                self.store.save_found(folder, validity, found)
            else:
                self.store.save_list(folder, validity, found, not offset, more)
                if not offset and folder.upper() == "INBOX":
                    self._plan_ahead(folder, found)
            return found, more

        if not query and self.offline and time.monotonic() - self._failed_at < RETRY:
            if saved := self.saved_list(folder, limit, offset):
                return saved
        try:
            found, more = self._for_user(action)
        except Exception as error:
            if not self.offline:
                raise
            if query:
                raise MailError(
                    "You're offline, so the server can't be searched. Ctrl+F searches saved mail."
                ) from error
            if saved := self.saved_list(folder, limit, offset):
                return saved
            raise
        return self._with_changes(folder, found), more

    def unread_count(self, folder: str) -> int:
        try:
            return self._for_user(lambda: self._call(self.inner.unread_count, folder))
        except Exception:
            saved = self.store.read_list(folder, 1000, 0) if self.offline else None
            if saved is None:
                raise
            return sum(m.unread for m in saved[0])

    def _with_changes(self, folder: str, found: list[Summary]) -> list[Summary]:
        """Apply changes that are still on their way to the server."""
        for where, uids, key, flag, on in list(self._changes):
            if where != folder:
                continue
            hit = [m for m in found if m.uid in uids or (key.isdigit() and m.thread_key == key)]
            if flag == "move":
                found = [m for m in found if m not in hit]
            for m in hit:
                if flag == "\\Seen":
                    m.unread = not on
                elif flag == "\\Flagged":
                    m.starred = on
        return found

    # --- reading ---

    def read_thread(self, folder: str, uids: list[int], thread_key: str) -> tuple[list[Email], int]:
        if saved := self.store.read_thread(folder, uids, thread_key):
            return saved
        try:
            return self._for_user(lambda: self._download(folder, uids, thread_key))
        except Exception as error:
            if not self.offline:
                raise
            if saved := self.store.read_thread(folder, uids, thread_key, partial=True):
                return saved
            raise MailError(
                "You're offline, and this message wasn't saved. It will open once you're connected."
            ) from error

    def _download(self, folder: str, uids: list[int], thread_key: str) -> tuple[list[Email], int]:
        emails, omitted = self._call(self.inner.read_thread, folder, uids, thread_key)
        self.store.save_thread(folder, self.inner.validity(folder), thread_key, emails, omitted)
        return emails, omitted

    # --- changing ---

    def _change(self, change: tuple, send: Callable[[], None], save: Callable[[], None]) -> None:
        self._changes.append(change)

        def action():
            self._call(send)
            save()

        try:
            self._for_user(action)
        except Exception as error:
            if self.offline:
                raise MailError("You're offline, so nothing was changed. Try again once you're connected.") from error
            raise
        finally:
            self._changes.remove(change)

    def set_flag(self, folder: str, uids: list[int], thread_key: str, flag: str, on: bool) -> None:
        args = (folder, uids, thread_key, flag, on)
        self._change(args, lambda: self.inner.set_flag(*args), lambda: self.store.set_flag(*args))

    def move(self, folder: str, uids: list[int], thread_key: str, role: str) -> None:
        self._change(
            (folder, uids, thread_key, "move", True),
            lambda: self.inner.move(folder, uids, thread_key, role),
            # Gmail takes trashed mail out of every other label too.
            lambda: self.store.remove(folder, uids, thread_key, role == "trash"),
        )

    def move_batch(self, folder: str, uids: list[int], validity: bytes, role: str) -> None:
        self._change(
            (folder, uids, "", "move", True),
            lambda: self.inner.move_batch(folder, uids, validity, role),
            lambda: self.store.remove(folder, uids, "", role == "trash"),
        )

    # --- fetching ahead ---

    def _plan_ahead(self, folder: str, found: list[Summary]) -> None:
        unread = [(folder, t) for t in group_threads(found) if t.unread]
        self._ahead = unread[:AHEAD] if self.fetch_ahead else []

    @property
    def has_ahead(self) -> bool:
        return bool(self._ahead and self.fetch_ahead and not (self.offline or self.store.closed))

    def fetch_next(self) -> None:
        """Save one unread conversation, if it's small. Gives way to anything the user does."""
        if not self._folders_checked:
            with self._lock:
                self._check_folders()
        while self.has_ahead and not self._waiting:
            try:
                folder, thread = self._ahead.pop(0)
            except IndexError:
                return
            args = (folder, thread.uids, thread.key)
            if self.store.has_thread(*args):
                continue
            with self._lock:
                size = self._call(self.inner.thread_size, *args)
            if size > SMALL:
                return
            if self._waiting:
                self._ahead.insert(0, (folder, thread))
            else:
                with self._lock:
                    self._download(*args)
            return

    # --- searching ---

    def search_saved(self, query: Query) -> tuple[list[Hit], int, int]:
        """Matches in saved mail, how many messages are saved, and how many with their text."""
        hits = [] if query.empty else self.store.search(query)
        hits = [h for h in hits if self._with_changes(h.folder, [h.summary])]
        return hits, *self.store.counts()

    def search_server(self, query: Query) -> tuple[list[Hit], str]:
        """Matches on the server, and what the server couldn't take into account."""
        folders = self.folders()
        gmail = self.account.provider_id == "gmail"
        if query.folder:
            name = query.folder.lower()
            chosen = [f for f in folders if name == f.role or name in f.label.lower()][:1]
            if not chosen:
                raise MailError(f"There is no folder called {query.folder}.")
        else:
            roles = ("all",) if gmail else ("inbox", "archive", "sent")
            chosen = [f for f in folders if f.role in roles] or [f for f in folders if f.role == "inbox"]
        hits: dict[tuple, Hit] = {}
        for folder in chosen:
            request = (search.to_gmail(query) or "in:anywhere") if gmail else search.to_imap(query)
            found, _ = self.list_messages(folder.name, SERVER_RESULTS, 0, request)
            for m in found:
                hit = Hit(folder.name, folder.label, folder.role, m, m.sender, m.to, m.subject, from_server=True)
                hits.setdefault(hit.key, hit)
        ignored = "has:attachment" if query.attachment and not gmail else ""
        return sorted(hits.values(), key=lambda h: h.summary.date, reverse=True), ignored

    def saved_conversation(self, hit: Hit) -> Thread:
        """The whole conversation a result belongs to, as far as it's saved."""
        found = self.store.conversation(hit.folder, hit.summary.thread_key)
        self.inner.expect_validity(hit.folder, self.store.validity(hit.folder))
        found = self._with_changes(hit.folder, found)
        if hit.summary.uid not in [m.uid for m in found]:
            found = [hit.summary]
        return Thread(hit.summary.thread_key, found)
