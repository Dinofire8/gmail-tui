"""Conversations to come back to. Kept in a local file; nothing changes on the server."""

import hashlib
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace

from gmail_tui.jsonfile import locked, read_json, write_json
from gmail_tui.models import Summary, Thread, display_name, split_addresses

FILE = "later.json"
SNOOZE, WAITING, OWED = "snooze", "waiting", "owed"
BACK, REPLIED, DUE = "back", "replied", "due"


@dataclass
class Item:
    account: str
    kind: str
    key: str  # the conversation: a thread id or Message-ID, which outlive UIDs
    who: str
    subject: str
    newest: float  # date of the latest message when this was set
    since: float
    until: float = 0
    state: str = ""


def lasting_key(thread: Thread) -> str:
    if not thread.key.startswith("uid:"):
        return thread.key
    # No Message-ID at all: recognize the message by what it says.
    first = thread.messages[-1]
    text = f"{first.sender}\n{first.to}\n{first.subject}\n{first.date.timestamp()}"
    return "hash:" + hashlib.sha256(text.encode()).hexdigest()[:24]


def make_item(account: str, kind: str, thread: Thread, until: float = 0) -> Item:
    latest = thread.latest
    mine = any(a.lower() == account.lower() for _, a in split_addresses(latest.sender))
    others = [name or addr for name, addr in split_addresses(latest.to)]
    who = ", ".join(others) if mine and others else display_name(latest.sender)
    return Item(
        account, kind, lasting_key(thread), who, latest.subject or "(no subject)",
        latest.date.timestamp(), time.time(), until,
    )


def _load() -> list[Item]:
    items = []
    for entry in read_json(FILE, list) or []:
        try:
            item = Item(**entry)
            if all(isinstance(n, int | float) for n in (item.newest, item.since, item.until)):
                items.append(item)
        except TypeError:
            continue
    return items


class Later:
    def __init__(self, warn: Callable[[str], None]) -> None:
        self.warn = warn
        self.items = _load()

    def find(self, account: str, kind: str, key: str) -> Item | None:
        return next((i for i in self.all(account, kind) if i.key == key), None)

    def all(self, account: str, kind: str) -> list[Item]:
        found = [i for i in self.items if i.account == account and i.kind == kind]
        return sorted(found, key=lambda i: (i.until, i.since))

    def _replace(self, old: Item, new: Item | None) -> None:
        def without(items: list[Item]) -> list[Item]:
            kept = [i for i in items if (i.account, i.kind, i.key) != (old.account, old.kind, old.key)]
            return kept + ([new] if new else [])

        self.items = without(self.items)
        try:
            with locked():
                # Start from the file, as another window may have changed it.
                self.items = without(_load())
                write_json(FILE, [asdict(i) for i in self.items])
        except OSError as error:
            self.warn(f"Couldn't save this for next time: {error}")

    def put(self, item: Item) -> None:
        self._replace(item, item)

    def drop(self, item: Item | None) -> None:
        if item:
            self._replace(item, None)


def snoozed_now(account: str) -> set[str]:
    """Lasting keys of conversations that are hidden until later."""
    return {
        i.key for i in _load()
        if i.account == account and i.kind == SNOOZE and i.state != BACK and i.until > time.time()
    }


@locked()
def forget(account: str) -> None:
    """Drop everything about an account that is being removed."""
    items = _load()
    left = [i for i in items if i.account != account]
    if len(left) < len(items):
        write_json(FILE, [asdict(i) for i in left])


def look_up(client, item: Item) -> list[tuple[str, list[Summary]]]:
    """The conversation on the server, by folder. The folder with the newest message is first."""
    if item.kind == SNOOZE:
        folders = [client.folder("inbox")]
    else:
        every = client.folder("all")
        folders = [every] if every else [client.folder(r) for r in ("inbox", "archive", "sent")]
    found = [(f.name, client.find_thread(f.name, item.key)) for f in folders if f]
    return sorted(
        [pair for pair in found if pair[1]],
        key=lambda pair: max(m.date for m in pair[1]), reverse=True,
    )


def _answer(item: Item, messages: list[Summary]) -> Summary | None:
    for message in sorted(messages, key=lambda m: m.date, reverse=True):
        if message.date.timestamp() <= item.newest:
            return None
        mine = any(a.lower() == item.account.lower() for _, a in split_addresses(message.sender))
        if mine == (item.kind == OWED):
            return message
    return None


def settle(later: Later, item: Item, messages: list[Summary]) -> Summary | None:
    """Finish an item if a newer message answers it: theirs if waiting, yours if owed."""
    message = _answer(item, messages)
    if message is None:
        return None
    if item.kind == OWED:
        later.drop(item)
    elif item.state != REPLIED:
        later.put(replace(item, state=REPLIED, who=display_name(message.sender)))
    return message
