"""Stands in for the mail server, with everything in memory."""

import email
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from functools import cached_property
from imaplib import Time2Internaldate

from gmail_tui import search
from gmail_tui.accounts import Account
from gmail_tui.client import MAX_THREAD_MESSAGES, Folder, MailClient, MailError
from gmail_tui.demo import letters
from gmail_tui.demo.letters import Letter
from gmail_tui.demo.structure import describe
from gmail_tui.models import Email, Summary, parse_sender
from gmail_tui.shelf.files import sections

FOLDERS = [
    Folder("INBOX", "Inbox", "inbox"), Folder("Starred", "Starred", "starred"),
    Folder("Sent", "Sent", "sent"), Folder("All Mail", "All Mail", "all"),
    Folder("Spam", "Spam", "spam"), Folder("Trash", "Trash", "trash"),
    Folder("Receipts", "Receipts"), Folder("Travel", "Travel"),
]
HIDDEN = ("Spam", "Trash")  # left out of All Mail and Starred
ANSWER_AFTER = 20  # seconds


@dataclass
class Item:
    uid: int
    raw: bytes
    when: datetime
    thread: str
    home: str
    seen: bool
    starred: bool

    @cached_property
    def _headers(self) -> Summary:
        head = self.raw.partition(b"\n\n")[0] + b"\n\n"
        return Summary.from_headers(self.uid, head, set(), self.when, self.thread)

    @cached_property
    def message_id(self) -> str:
        head = self.raw.partition(b"\n\n")[0] + b"\n\n"
        return str(email.message_from_bytes(head).get("Message-ID", "")).strip()

    @property
    def summary(self) -> Summary:
        return replace(self._headers, unread=not self.seen, starred=self.starred)


class Mailbox:
    """The mail of one account. It outlives the clients that use it."""

    def __init__(self, account: str, mail: list[Letter], coming: list[tuple[int, Letter]] = ()) -> None:
        self.account = account
        self.lock = threading.RLock()
        self.items: dict[int, Item] = {}
        self.threads: dict[str, tuple[str, str]] = {}  # by talk: thread number and first Message-ID
        self.numbers = 0
        self.started = time.monotonic()
        self.coming = list(coming)
        for letter in sorted(mail, key=lambda m: m.when):
            self.add(letter)

    def add(self, letter: Letter) -> Item:
        uid = self.next_uid()
        ident = f"<{uid}@demo.example.com>"
        thread, first = self.threads.setdefault(letter.talk or ident, (str(9000 + uid), ident))
        return self.put(letters.build(letter, ident, first), letter.when, thread, letter.home,
                        not letter.unread, letter.starred)

    def next_uid(self) -> int:
        self.numbers += 1
        return self.numbers

    def put(self, raw: bytes, when: datetime, thread: str, home: str, seen: bool, starred: bool) -> Item:
        item = Item(self.next_uid(), raw, when, thread, home, seen, starred)
        self.items[item.uid] = item
        return item

    def receive(self) -> None:
        """Let in the mail that is due by now."""
        passed = time.monotonic() - self.started
        due = [letter for after, letter in self.coming if after <= passed]
        self.coming = [(after, letter) for after, letter in self.coming if after > passed]
        for letter in due:
            letter.when = datetime.now()
            self.add(letter)

    def expect(self, letter: Letter, seconds: int) -> None:
        self.coming.append((time.monotonic() - self.started + seconds, letter))

    def inside(self, folder: str) -> list[Item]:
        """What a folder holds, newest first."""
        def belongs(item: Item) -> bool:
            if folder == "All Mail":
                return item.home not in HIDDEN
            if folder == "Starred":
                return item.starred and item.home not in HIDDEN
            return item.home == folder

        return sorted(filter(belongs, self.items.values()), key=lambda i: (i.when, i.uid), reverse=True)


def _keys_to_query(keys: list[tuple[str, str]]) -> search.Query:
    """Understand IMAP search keys the way a server would."""
    query = search.Query()
    columns = {"FROM": "sender", "TO": "recipient", "SUBJECT": "subject", "TEXT": ""}
    for key, text in keys:
        if key in columns:
            query.terms.append(search.Term(text, columns[key]))
        elif key in ("UNSEEN", "SEEN"):
            query.unread = key == "UNSEEN"
        elif key in ("FLAGGED", "UNFLAGGED"):
            query.starred = key == "FLAGGED"
        elif key in ("SINCE", "BEFORE"):
            day = datetime.strptime(text, "%d-%b-%Y").date()
            query.after, query.before = (day, query.before) if key == "SINCE" else (query.after, day)
    return query


def _matches(item: Item, query: search.Query) -> bool:
    summary = item.summary
    day: date = item.when.date()
    if (
        (query.unread is not None and summary.unread != query.unread)
        or (query.starred is not None and summary.starred != query.starred)
        or (query.after and day < query.after) or (query.before and day >= query.before)
    ):
        return False
    mail = Email.from_bytes(item.raw) if query.attachment or any(not t.column for t in query.terms) else None
    if query.attachment and not mail.attachments:
        return False
    fields = {"sender": summary.sender, "recipient": summary.to, "subject": summary.subject}
    everything = "\n".join([*fields.values(), mail.body if mail else ""])
    return all(t.text.lower() in fields.get(t.column, everything).lower() for t in query.terms)


class Connection:
    """The few server commands that mail rules and the daily edition send themselves."""

    capabilities = ("IMAP4REV1", "MOVE", "X-GM-EXT-1")

    def __init__(self, mailbox: Mailbox) -> None:
        self.mailbox = mailbox
        self.folder = ""

    def select(self, name: str) -> tuple:
        self.folder = name.strip('"')
        return "OK", [str(len(self.mailbox.inside(self.folder))).encode()]

    def response(self, code: str) -> tuple:
        return code, [b"1" if code == "UIDVALIDITY" else None]

    def noop(self) -> tuple:
        self.mailbox.receive()
        return "OK", [b""]

    def shutdown(self) -> None:
        pass

    def uid(self, command: str, *args: str) -> tuple:
        action = {
            "SEARCH": self._search, "FETCH": self._fetch, "STORE": self._store,
            "MOVE": self._put, "COPY": self._put,  # a message is only ever in one place
        }.get(command)
        if action is None:
            raise MailError("That isn't part of the demo.")
        return "OK", action(*args)

    def _chosen(self, uids: str) -> list[Item]:
        items = sorted(self.mailbox.inside(self.folder), key=lambda i: i.uid)
        top = items[-1].uid if items else 0
        chosen = set()
        for part in uids.split(","):
            first, _, last = part.partition(":")
            ends = [top if end == "*" else int(end) for end in (first, last or first)]
            chosen |= {i.uid for i in items if min(ends) <= i.uid <= max(ends)}
        return [i for i in items if i.uid in chosen]

    def fetch(self, places: str, what: str) -> tuple:
        """Fetch by position in the folder instead of by UID."""
        first, _, last = places.partition(":")
        uids = sorted(i.uid for i in self.mailbox.inside(self.folder))[int(first) - 1:int(last or first)]
        return "OK", self._fetch(",".join(map(str, uids)), what)

    def _search(self, key: str, *rest: str) -> list:
        if key == "UID":
            found = self._chosen(rest[0])
        elif key == "UNSEEN":
            found = [i for i in self._chosen("1:*") if not i.seen]
        elif key == "ON":
            day = datetime.strptime(rest[0], "%d-%b-%Y").date()
            found = [i for i in self._chosen("1:*") if i.when.date() == day]
        elif key == "HEADER" and rest[0] == "Message-ID":
            found = [i for i in self._chosen("1:*") if i.message_id == rest[1].strip('"')]
        else:
            raise MailError("That isn't part of the demo.")
        return [" ".join(str(i.uid) for i in found).encode()]

    def _fetch(self, uids: str, what: str) -> list:
        rows = []
        order = {uid: n for n, uid in enumerate(sorted(i.uid for i in self.mailbox.inside(self.folder)), 1)}
        for item in self._chosen(uids):
            flags = " ".join(["\\Seen"] * item.seen + ["\\Flagged"] * item.starred)
            meta = (
                f"{order[item.uid]} (UID {item.uid} FLAGS ({flags}) X-GM-THRID {item.thread} "
                f"INTERNALDATE {Time2Internaldate(item.when.astimezone())}"
            )
            if "BODYSTRUCTURE" in what:
                meta += f" BODYSTRUCTURE {describe(email.message_from_bytes(item.raw))}"
            if part := re.search(r"PEEK\[([\d.]+)\]", what):
                parts = dict(sections(email.message_from_bytes(item.raw)))
                body = str(parts[part[1]].get_payload()).encode() if part[1] in parts else b""
                rows += [(f"{meta} BODY[{part[1]}] {{{len(body)}}}".encode(), body), b")"]
            elif "HEADER" in what:
                head = item.raw.partition(b"\n\n")[0] + b"\n\n"
                rows += [(f"{meta} BODY[HEADER] {{{len(head)}}}".encode(), head), b")"]
            else:
                rows.append(f"{meta})".encode())
        return rows or [None]

    def _store(self, uids: str, how: str, flags: str) -> list:
        for item in self._chosen(uids):
            for flag in re.findall(r"\\\w+", flags):
                if flag == "\\Seen":
                    item.seen = how[0] == "+"
                elif flag == "\\Flagged":
                    item.starred = how[0] == "+"
        return [None]

    def _put(self, uids: str, folder: str) -> list:
        name = folder.strip('"')
        for item in self._chosen(uids):
            item.home = "" if name == "All Mail" else name
        return [None]


class DemoClient(MailClient):
    """Answers like MailClient. Whatever isn't replaced here fails instead of connecting."""

    def __init__(self, account: Account, mailbox: Mailbox) -> None:
        super().__init__(account, "demo")
        self.mailbox = mailbox

    def _open_imap(self):
        raise MailError("That isn't part of the demo.")

    _open_smtp = _open_imap

    def _connect(self) -> Connection:
        if self._conn is None:
            self._conn, self._selected, self._gmail = Connection(self.mailbox), None, True
        return self._conn

    def _run[T](self, action: Callable[[Connection], T]) -> T:
        with self.mailbox.lock:
            return super()._run(action)

    def _find(self, folder: str, uids: list[int], thread_key: str = "") -> list[Item]:
        """Messages by number, with the rest of their conversation if it's in the same folder."""
        return [i for i in self.mailbox.inside(folder) if i.uid in uids or i.thread == thread_key]

    # --- reading ---

    def check(self) -> None:
        pass

    def folders(self) -> list[Folder]:
        return FOLDERS

    def list_messages(self, folder, limit, offset=0, query="") -> tuple[list[Summary], bool]:
        with self.mailbox.lock:
            self.mailbox.receive()
            found = self.mailbox.inside(folder)
            if query:
                wanted = search.parse(query.replace("-is:starred", "is:unstarred")) if isinstance(
                    query, str
                ) else _keys_to_query(query)
                found = [i for i in found if _matches(i, wanted)]
            return [i.summary for i in found[offset:offset + limit]], len(found) > offset + limit

    def find_thread(self, folder: str, thread_key: str) -> list[Summary]:
        with self.mailbox.lock:
            self.mailbox.receive()
            return [i.summary for i in self._find(folder, [], thread_key)]

    def read_thread(self, folder: str, uids: list[int], thread_key: str) -> tuple[list[Email], int]:
        with self.mailbox.lock:
            found = self._find(folder, uids, thread_key)
        if not found:
            raise MailError("This message is no longer in the folder.")
        shown = found[:MAX_THREAD_MESSAGES]
        return [Email.from_bytes(i.raw, i.uid) for i in shown], len(found) - len(shown)

    def header(self, folder: str, uid: int, name: str) -> str:
        with self.mailbox.lock:
            head = self.mailbox.items[uid].raw.partition(b"\n\n")[0] if uid in self.mailbox.items else b""
        return str(email.message_from_bytes(head).get(name, ""))

    def find_from(self, folder: str, address: str) -> tuple[list[int], int, bytes]:
        with self.mailbox.lock:
            mine = [
                i for i in self.mailbox.inside(folder)
                if parse_sender(i.summary.sender)[1].lower() == address.lower()
            ]
        return [i.uid for i in mine if not i.starred], sum(i.starred for i in mine), b"1"

    def thread_size(self, folder: str, uids: list[int], thread_key: str) -> int:
        with self.mailbox.lock:
            return sum(len(i.raw) for i in self._find(folder, uids, thread_key))

    def validity(self, folder: str) -> str:
        return "1"

    def expect_validity(self, folder: str, validity: str) -> None:
        pass

    # --- changing ---

    def set_flag(self, folder: str, uids: list[int], thread_key: str, flag: str, on: bool) -> None:
        with self.mailbox.lock:
            for item in self._find(folder, uids, thread_key):
                if flag == "\\Seen":
                    item.seen = on
                elif flag == "\\Flagged":
                    item.starred = on

    def move(self, folder: str, uids: list[int], thread_key: str, role: str) -> None:
        target = {"archive": "", "all": "", "inbox": "INBOX", "trash": "Trash", "spam": "Spam"}.get(role)
        if target is None:
            raise MailError("That isn't part of the demo.")
        with self.mailbox.lock:
            for item in self._find(folder, uids, thread_key):
                item.home = target

    def move_batch(self, folder: str, uids: list[int], validity: bytes, role: str) -> None:
        self.move(folder, uids, "", role)

    # --- sending ---

    def send(self, message: EmailMessage) -> None:
        """Put the message in Sent. A made-up answer follows."""
        with self.mailbox.lock:
            first = str(message["References"] or "").split()[:1]
            thread = next((t for t, ident in self.mailbox.threads.values() if [ident] == first), "")
            now = datetime.now()
            ident = str(message["Message-ID"])
            if not thread:
                thread = str(9000 + self.mailbox.next_uid())
                self.mailbox.threads[ident] = (thread, ident)
            self.mailbox.put(message.as_bytes(), now, thread, "Sent", True, False)
            automatic = str(message["To"]).startswith("unsubscribe@") or any(
                part.get_content_type() == "text/calendar" for part in message.walk()
            )
            if not automatic:
                answer = letters.answer(message, now + timedelta(seconds=ANSWER_AFTER))
                answer.talk = next(talk for talk, (t, _) in self.mailbox.threads.items() if t == thread)
                self.mailbox.expect(answer, ANSWER_AFTER)

    def was_sent(self, message_id: str) -> bool:
        with self.mailbox.lock:
            return any(message_id.encode() in i.raw for i in self.mailbox.inside("Sent"))

    def save_sent(self, message: EmailMessage) -> None:
        pass  # send has already done it
