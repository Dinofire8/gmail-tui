"""Mail rules: what they match, what they do, and the record of what they did."""

import fcntl
import hashlib
import os
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime

from gmail_tui import localdata
from gmail_tui.models import Summary, parse_sender, split_addresses

CAP = 25  # messages a rule may touch in one go before it has to ask
KEEP_LOG = 2000  # messages remembered in the activity log
KEEP_PRACTICE = 300
KEEP_KEYS = 5000

ON, PRACTICE = "on", "practice"  # how a rule ran, in the log
MANUAL = "manual"
DONE, WOULD, UNSURE, UNDONE = "done", "would", "unsure", "undone"

_lock = threading.RLock()


@dataclass
class Item:
    """An inbox message as rules see it."""

    summary: Summary
    message_id: str = ""
    cc: str = ""

    @property
    def uid(self) -> int:
        return self.summary.uid

    @property
    def key(self) -> str:
        """The same for one message wherever it's moved, unlike its UID."""
        s = self.summary
        text = self.message_id or f"{s.sender}|{s.subject}|{s.date.timestamp()}"
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


@dataclass
class Rule:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    # Conditions. All of the ones that are set must hold; a list needs any one of its items.
    senders: list[str] = field(default_factory=list)  # a@b.c, *@b.c or *@*.b.c
    sender_has: list[str] = field(default_factory=list)
    recipients: list[str] = field(default_factory=list)
    recipient_has: list[str] = field(default_factory=list)
    subject_has: list[str] = field(default_factory=list)
    lists: bool | None = None
    unread: bool | None = None
    older: int = 0  # seconds
    # Actions
    mark_read: bool = False
    star: bool = False
    move: str = ""  # archive, trash or folder
    folder: str = ""  # as the server spells it, when move is "folder"
    label: str = ""
    cap: int = CAP
    on: bool = False  # otherwise it only practices
    since: int = 0  # when it was made, changed or switched on; older mail is left alone

    def same_as(self, other: "Rule") -> bool:
        """Whether both match and do the same, whatever their state."""
        ignore = {"id", "cap", "on", "since"}
        return all(
            getattr(self, f.name) == getattr(other, f.name) for f in fields(self) if f.name not in ignore
        )

    @property
    def problem(self) -> str:
        """Why this rule can't be used yet, or an empty string."""
        if not (self.senders or self.sender_has or self.recipients or self.recipient_has
                or self.subject_has or self.lists is not None or self.unread is not None
                or self.older):
            return "Say which mail it's for. A rule for all mail isn't allowed."
        if not (self.mark_read or self.star or self.move):
            return "Say what to do with it: star, mark read, archive, trash or move to a folder."
        if self.star and self.move:
            return "Starred mail is never moved by a rule, so it can't both star and move."
        if self.move == "folder" and not self.folder:
            return "Choose a folder to move it to."
        return ""


def address_matches(pattern: str, address: str) -> bool:
    pattern, address = pattern.lower(), address.lower()
    if "@" not in address:
        return False
    if pattern.startswith("*@*."):
        return address.rpartition("@")[2].endswith(pattern[3:])
    if pattern.startswith("*@"):
        return address.rpartition("@")[2] == pattern[2:]
    return address == pattern


def _has(needles: list[str], text: str) -> bool:
    text = text.casefold()
    return any(needle.casefold() in text for needle in needles)


def matches(rule: Rule, item: Item, now: float) -> bool:
    mail = item.summary
    if rule.problem:
        return False
    if rule.senders or rule.sender_has:
        name, address = parse_sender(mail.sender)
        if rule.senders and not any(address_matches(p, address) for p in rule.senders):
            return False
        if rule.sender_has and not _has(rule.sender_has, f"{name} {address}"):
            return False
    if rule.recipients or rule.recipient_has:
        people = split_addresses(mail.to, item.cc)
        if rule.recipients and not any(
            address_matches(p, address) for p in rule.recipients for _, address in people
        ):
            return False
        if rule.recipient_has and not _has(
            rule.recipient_has, "\n".join(f"{name} {address}" for name, address in people)
        ):
            return False
    if rule.subject_has and not _has(rule.subject_has, mail.subject):
        return False
    if rule.lists is not None and mail.bulk != rule.lists:
        return False
    if rule.unread is not None and mail.unread != rule.unread:
        return False
    return not rule.older or now - mail.date.timestamp() >= rule.older


def effects(rule: Rule, item: Item) -> list[str]:
    """What the rule would change about a message it matches."""
    changes = []
    if rule.mark_read and item.summary.unread:
        changes.append("read")
    if rule.star and not item.summary.starred:
        changes.append("star")
    if rule.move:
        changes.append("move")
    return changes


@dataclass
class Plan:
    """What a rule would do to a set of messages."""

    items: list[Item]
    starred: int = 0  # matched, but left alone


def plan(rule: Rule, items: list[Item], now: float) -> Plan:
    guarded = {i.summary.thread_key for i in items if i.summary.starred} if rule.move else set()
    chosen, starred = [], 0
    for item in items:
        if not matches(rule, item, now) or not effects(rule, item):
            continue
        if item.summary.thread_key in guarded:
            starred += 1
        else:
            chosen.append(item)
    return Plan(chosen, starred)


# --- what is kept on disk ---


@dataclass
class Entry:
    """One message in the activity log, with what undo needs to find it again."""

    sender: str
    subject: str
    when: int
    key: str
    message_id: str = ""
    changed: list[str] = field(default_factory=list)
    folder: str = ""  # where it is now
    label: str = ""
    uid: int = 0
    validity: str = ""
    state: str = DONE

    @property
    def undoable(self) -> bool:
        return self.state in (DONE, UNSURE)


@dataclass
class Run:
    rule: str
    title: str
    kind: str
    at: int
    items: list[Entry]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass
class State:
    """How far a rule has got. Starts over whenever the rule's `since` changes."""

    since: int = -1
    validity: str = ""
    start: int = 0  # messages up to this UID were there before, or have been judged
    handled: list[str] = field(default_factory=list)
    held: int = 0  # over the cap: paused until the user decides about this many
    error: str = ""


@dataclass
class Book:
    rules: list[Rule] = field(default_factory=list)
    states: dict[str, State] = field(default_factory=dict)
    log: list[Run] = field(default_factory=list)  # newest first
    left_alone: list[str] = field(default_factory=list)  # put back by the user
    dismissed: list[str] = field(default_factory=list)  # suggestions

    def rule(self, id: str) -> Rule | None:
        return next((r for r in self.rules if r.id == id), None)

    def state(self, rule: Rule) -> State:
        return self.states.setdefault(rule.id, State())

    def put(self, rule: Rule) -> None:
        """Add or replace a rule. Any change to it starts it over."""
        old = self.rule(rule.id)
        if old is None:
            self.rules.append(rule)
        else:
            self.rules[self.rules.index(old)] = rule
        self.states.pop(rule.id, None)

    def remove(self, id: str) -> None:
        self.rules = [r for r in self.rules if r.id != id]
        self.states.pop(id, None)

    def record(self, run: Run) -> None:
        """Add to the log, joining the practice of one rule into one entry a day."""
        same_day = datetime.fromtimestamp(run.at).date()
        last = next((
            r for r in self.log if r.rule == run.rule and r.kind == run.kind == PRACTICE
            and r.title == run.title and datetime.fromtimestamp(r.at).date() == same_day
        ), None)
        if last:
            last.items = run.items + last.items
            last.at = run.at
            self.log.remove(last)
            self.log.insert(0, last)
        else:
            self.log.insert(0, run)
        self._trim()

    def _trim(self) -> None:
        # Practice is only for show, so it mustn't push out what can be undone.
        for practice, limit in ((True, KEEP_PRACTICE), (False, KEEP_LOG)):
            count = 0
            for run in self.log:
                if (run.kind == PRACTICE) == practice:
                    run.items = run.items[:max(0, limit - count)]
                    count += len(run.items)
        self.log = [r for r in self.log if r.items]


def _build[T](kind: type[T], data: dict) -> T:
    names = {f.name for f in fields(kind)}
    return kind(**{k: v for k, v in data.items() if k in names})


def read_book(data: dict) -> Book:
    """Raises ValueError if it isn't a book."""
    try:
        log = [
            _build(Run, {**run, "items": [_build(Entry, e) for e in run["items"]]})
            for run in data.get("log", [])
        ]
        return Book(
            [_build(Rule, r) for r in data.get("rules", [])],
            {k: _build(State, v) for k, v in data.get("states", {}).items()},
            log, list(data.get("left_alone", [])), list(data.get("dismissed", [])),
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Not a list of rules") from error


def load(email: str) -> Book:
    try:
        return read_book(localdata.load("autopilot", email))
    except ValueError:
        localdata.reject("autopilot", email)
        return Book()


@contextmanager
def _locked(kind: str, email: str, patience: float) -> Iterator[bool]:
    path = localdata.path_for(kind, email)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        until = time.monotonic() + patience
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    yield False
                    return
                time.sleep(0.05)
        yield True
    finally:
        os.close(handle)


@contextmanager
def changing(email: str, create: bool = False) -> Iterator[Book]:
    """Load, change and save, also when another copy of the app does the same.

    Without `create`, nothing is written once the account has been removed.
    """
    with _lock, _locked("autopilot-edit", email, 10) as mine:
        if not mine:
            raise OSError("Another copy of gmail-tui is changing the rules. Try again.")
        book = load(email)
        yield book
        if create or localdata.path_for("autopilot", email).exists():
            localdata.save("autopilot", email, asdict(book))


def running(email: str, patience: float = 0):
    """Only one thing may carry out rules at a time, in any copy of the app."""
    return _locked("autopilot-run", email, patience)


def exists(email: str) -> bool:
    return localdata.path_for("autopilot", email).exists()

