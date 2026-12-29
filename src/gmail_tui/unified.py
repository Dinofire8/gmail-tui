"""The inboxes of several accounts as one list.

UIDs, conversation keys and even Message-IDs can be the same in two accounts. So in the
combined list every UID and key also says which account it's from, and `source` turns a
conversation back into what its own account calls it. Nothing here can change mail:
changes go to the client that `source` gives.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime

from gmail_tui.auth import AuthError
from gmail_tui.client import CONNECTION_ERRORS, Folder, MailError
from gmail_tui.models import Summary, Thread
from gmail_tui.search import Query
from gmail_tui.store import Hit

INBOX = Folder("", "All inboxes", "inbox")
SPAN = 1 << 32  # one more than the highest UID that IMAP allows
PATIENCE = 2.0  # seconds to wait for every account before showing what's there
SEARCH_TIME = 15  # seconds for a search on the servers
LOADING = "still loading"


@dataclass(frozen=True)
class Source:
    """Where a conversation really is, with the UIDs and key used there."""

    client: object
    folder: str
    thread: Thread

    @property
    def email(self) -> str:
        return self.client.account.email


@dataclass(eq=False)
class Job:
    """One account being asked for its list."""

    size: int
    query: str
    again: bool = False  # asked for the same once more meanwhile
    repeated: bool = field(default=False, init=False)


def in_parallel(functions: list[Callable], seconds: float | None = None) -> list:
    """The result of each function, or the exception it raised.

    The threads are daemons, so a stalled connection can't keep the app from quitting.
    """
    results: list = [TimeoutError("It took too long to answer.")] * len(functions)

    def run(index: int) -> None:
        try:
            results[index] = functions[index]()
        except Exception as error:
            results[index] = error

    threads = [threading.Thread(target=run, args=(i,), daemon=True) for i in range(len(functions))]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + (seconds or 3600)
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    return list(results)


def describe(error: Exception) -> str:
    if isinstance(error, AuthError):
        return "can't sign in"
    if isinstance(error, CONNECTION_ERRORS) or isinstance(error.__cause__, CONNECTION_ERRORS):
        return "offline"
    return "can't load"


class AllInboxes:
    """Stands in for a client where a list is loaded or searched."""

    def __init__(self, members: list, arrived: Callable[[], None] = lambda: None) -> None:
        """`arrived` is called from a thread when a slow account answers after all."""
        self.members = members
        self.arrived = arrived
        self.problems: dict[int, str] = {}  # by account, in a few words
        self.errors: dict[int, Exception] = {}
        self.names: dict[int, str] = {}  # what each server calls its inbox
        self.pages: dict[int, tuple[list[Summary], bool]] = {}  # answers to the latest request
        self.asked = (0, "")  # how many messages, and which
        self.turn = 0
        self.waiting: set[int] = set()
        self.late: set[int] = set()
        self.jobs: dict[int, Job] = {}  # under way
        self.unsearched: list[str] = []  # accounts the last server search left out
        self.changed = threading.Condition()

    # --- telling accounts apart ---

    @staticmethod
    def slot(uid: int) -> int:
        return uid // SPAN - 1

    @staticmethod
    def uid(slot: int, own: int) -> int:
        return (slot + 1) * SPAN + own

    @staticmethod
    def own_uid(message: Summary) -> int:
        return message.uid % SPAN

    def _wrap(self, slot: int, message: Summary) -> Summary:
        return replace(
            message, uid=self.uid(slot, message.uid), thread_key=f"{slot}/{message.thread_key}"
        )

    def _unwrap(self, message: Summary) -> Summary:
        return replace(
            message, uid=self.own_uid(message), thread_key=message.thread_key.partition("/")[2]
        )

    def member_of(self, message: Summary):
        slot = self.slot(message.uid)
        if slot < 0:
            raise ValueError("This message doesn't say which account it's from")
        return self.members[slot]

    def source(self, thread: Thread) -> Source:
        [client] = {id(c): c for c in map(self.member_of, thread.messages)}.values()
        slot = self.slot(thread.latest.uid)
        messages = [self._unwrap(m) for m in thread.messages]
        return Source(client, self.names.get(slot, "INBOX"), Thread(messages[0].thread_key, messages))

    def adopt(self, client, messages: list[Summary]) -> list[Summary]:
        """Messages from one account, as they appear in the combined list."""
        slot = self.members.index(client)
        return [self._wrap(slot, m) for m in messages]

    # --- standing in for a client ---

    def folders(self) -> list[Folder]:
        return [INBOX]

    def folder(self, role: str) -> Folder | None:
        return INBOX if role == "inbox" else None

    @property
    def offline(self) -> bool:
        return all(getattr(c, "offline", False) for c in self.members)

    @property
    def saved_at(self) -> datetime | None:
        return min((d for c in self.members if (d := getattr(c, "saved_at", None))), default=None)

    def check(self) -> None:
        checks = in_parallel([client.check for client in self.members])
        if all(isinstance(check, Exception) for check in checks):
            raise checks[0]

    @property
    def has_ahead(self) -> bool:
        return any(getattr(c, "has_ahead", False) for c in self.members)

    def fetch_next(self) -> None:
        for client in self.members:
            if getattr(client, "has_ahead", False):
                client.fetch_next()
                return

    def _name(self, slot: int) -> str:
        if slot not in self.names:
            folder = self.members[slot].folder("inbox")
            if folder is None:
                raise MailError("This account has no inbox folder")
            self.names[slot] = folder.name
        return self.names[slot]

    def known_name(self, slot: int) -> str:
        """What a server calls its inbox, as far as that's known without asking it."""
        if slot in self.names:
            return self.names[slot]
        store = getattr(self.members[slot], "store", None)
        return self._name(slot) if store and store.folders() else "INBOX"

    # --- lists ---

    def saved_list(self, folder: str, limit: int, offset: int = 0) -> tuple[list[Summary], bool] | None:
        """What the lists looked like last time. Never asks a server."""
        pages = []
        for slot, client in enumerate(self.members):
            store = getattr(client, "store", None)
            if store and store.folders() and (page := client.saved_list(self._name(slot), limit)):
                pages.append(([self._wrap(slot, m) for m in page[0]], page[1]))
        return self._merge(pages, limit) if pages else None

    @staticmethod
    def _merge(pages: list[tuple[list[Summary], bool]], size: int) -> tuple[list[Summary], bool]:
        found = sorted(
            (m for messages, _ in pages for m in messages), key=lambda m: (m.date, m.uid), reverse=True
        )
        return found[:size], len(found) > size or any(more for _, more in pages)

    def list_messages(self, folder: str, limit: int, offset: int = 0, query="") -> tuple[list[Summary], bool]:
        """Ask every account at once, and return without the ones that are slow or fail.

        The newest messages overall can all be from one account, so each is asked for the
        full number. `combined` gives the whole list, not just the part after `offset`.
        """
        with self.changed:
            self.turn += 1
            turn, self.asked = self.turn, (offset + limit, query)
            self.pages, self.errors, self.late = {}, {}, set()
            self.waiting = set(range(len(self.members)))
            for slot in self.waiting:
                job = self.jobs.get(slot)
                if job and (job.size, job.query) == self.asked:
                    job.again = True  # don't pile up requests for a slow account
                else:
                    job = self.jobs[slot] = Job(*self.asked)
                    threading.Thread(target=self._ask, args=(slot, job), daemon=True).start()
            deadline = time.monotonic() + PATIENCE
            while self.waiting and turn == self.turn:
                left = deadline - time.monotonic()
                if left <= 0 and self.pages:
                    break
                self.changed.wait(left if left > 0 else None)
            if turn != self.turn:
                return [], False
            self.late = set(self.waiting)
            for slot in self.late:
                self.problems[slot] = LOADING
            if not self.pages:
                raise next(iter(self.errors.values()))
            found, more = self._merge(list(self.pages.values()), offset + limit)
            return found[offset:], more

    def _ask(self, slot: int, job: Job) -> None:
        client = self.members[slot]
        while True:
            page, error = None, None
            try:
                found, more = client.list_messages(self._name(slot), job.size, 0, job.query)
                page = [self._wrap(slot, m) for m in found], more
            except Exception as problem:
                error = problem
            with self.changed:
                if self.jobs.get(slot) is not job:
                    return  # something else has been asked for since
                if error:
                    self.errors[slot] = error
                    self.problems[slot] = describe(error)
                else:
                    self.pages[slot] = page
                    self.problems.pop(slot, None)
                    if getattr(client, "offline", False):
                        self.problems[slot] = "offline"
                late = slot in self.late or job.repeated
                self.late.discard(slot)
                self.waiting.discard(slot)
                repeat, job.again, job.repeated = job.again, False, job.again
                if not repeat:
                    del self.jobs[slot]
                self.changed.notify_all()
            if late:
                self.arrived()
            if not repeat:
                return

    def combined(self, current: list[Summary]) -> tuple[list[Summary], bool]:
        """The list as it is now. Accounts that haven't answered keep what was shown."""
        with self.changed:
            pages = dict(self.pages)
            size = self.asked[0]
        kept = [m for m in current if self.slot(m.uid) not in pages]
        return self._merge([*pages.values(), (kept, False)], size)

    def answers(self, messages: list[Summary]) -> list[tuple[object, str, list[Summary]]]:
        """For each account that has answered: its client, inbox name and own messages."""
        with self.changed:
            slots = sorted(self.pages)
        return [
            (self.members[slot], self.names[slot],
             [self._unwrap(m) for m in messages if self.slot(m.uid) == slot]) for slot in slots
        ]

    # --- searching ---

    @property
    def store(self):
        """Closed only if no account saves mail."""
        stores = [c.store for c in self.members]
        return next((s for s in stores if not s.closed), stores[0])

    def _wrap_hit(self, slot: int, hit: Hit) -> Hit:
        return replace(hit, folder=f"{slot}/{hit.folder}", summary=self._wrap(slot, hit.summary))

    def _everywhere(self, search: Callable, seconds: float | None = None) -> list[tuple[int, tuple]]:
        """Search every account. Raises only if all of them fail."""
        answers = in_parallel([lambda c=c: search(c) for c in self.members], seconds)
        if all(isinstance(a, Exception) for a in answers):
            raise answers[0]
        self.unsearched = [
            c.account.email for c, a in zip(self.members, answers) if isinstance(a, Exception)
        ]
        return [(slot, a) for slot, a in enumerate(answers) if not isinstance(a, Exception)]

    def search_saved(self, query: Query) -> tuple[list[Hit], int, int]:
        hits, saved, texts = [], 0, 0
        for slot, (found, count, with_text) in self._everywhere(lambda c: c.search_saved(query)):
            hits += [self._wrap_hit(slot, h) for h in found]
            saved, texts = saved + count, texts + with_text
        return sorted(hits, key=lambda h: h.summary.date, reverse=True), saved, texts

    def search_server(self, query: Query) -> tuple[list[Hit], str]:
        hits, ignored = [], ""
        for slot, (found, left_out) in self._everywhere(lambda c: c.search_server(query), SEARCH_TIME):
            hits += [self._wrap_hit(slot, h) for h in found]
            ignored = ignored or left_out
        return sorted(hits, key=lambda h: h.summary.date, reverse=True), ignored

    def own_hit(self, hit: Hit) -> tuple[object, Hit]:
        """The account a result is from, and the result as that account knows it."""
        folder = hit.folder.partition("/")[2]
        return self.member_of(hit.summary), replace(hit, folder=folder, summary=self._unwrap(hit.summary))


# --- for code that works with one account or all of them ---


def members(client) -> list:
    return client.members if isinstance(client, AllInboxes) else [client]


def member(client, email: str):
    return next(c for c in members(client) if c.account.email == email)


def source(client, folder: str, thread: Thread) -> Source:
    return client.source(thread) if isinstance(client, AllInboxes) else Source(client, folder, thread)


def adopt(client, owner, messages: list[Summary]) -> list[Summary]:
    return client.adopt(owner, messages) if isinstance(client, AllInboxes) else messages


def own_hit(client, hit: Hit) -> tuple[object, Hit]:
    return client.own_hit(hit) if isinstance(client, AllInboxes) else (client, hit)
