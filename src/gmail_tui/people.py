"""The people behind the mail: who you write with, and who is waiting for you."""

import re
import statistics
from dataclasses import dataclass, field

from gmail_tui import insights, localdata
from gmail_tui.compose import _join
from gmail_tui.insights import DAY, Record
from gmail_tui.jsonfile import locked

ROBOT = re.compile(
    r"^(no|do.?not|donot|never)[-_.]?reply|^(mailer-daemon|postmaster|bounces?|notifications?"
    r"|alerts?|newsletter|news|marketing|updates?|receipts?|billing|invoices?|noreply)\b|noreply",
)
WAITING = (1 * DAY, 60 * DAY)  # too recent to nag about, and too old to matter


@dataclass
class Person:
    address: str
    name: str = ""
    received: list[Record] = field(default_factory=list)  # newest first
    sent: list[Record] = field(default_factory=list)
    nickname: str = ""
    note: str = ""

    @property
    def label(self) -> str:
        return self.nickname or self.name or self.address

    @property
    def history(self) -> list[Record]:
        return sorted(self.received + self.sent, key=lambda r: r.when, reverse=True)

    @property
    def last(self) -> int:
        return max((r[0].when for r in (self.received, self.sent) if r), default=0)

    @property
    def count(self) -> int:
        return len(self.received) + len(self.sent)

    @property
    def human(self) -> bool:
        """Someone you've written to, or who writes to you by hand as far as we can tell."""
        if self.sent or self.nickname or self.note:
            return True
        return not ROBOT.search(self.address) and not any(r.bulk for r in self.received)

    @property
    def mailto(self) -> str:
        """For the To field. Nicknames are private, so they're never used here."""
        return _join([(self.name, self.address)])

    def matches(self, query: str) -> bool:
        text = f"{self.nickname} {self.name} {self.address} {self.note}".casefold()
        return all(word in text for word in query.casefold().split())


def collect(records: list[Record], notes: dict | None = None) -> dict[str, Person]:
    """Everyone in the mail history by address, the ones you're closest to first."""
    people: dict[str, Person] = {}
    for record in records:
        targets = [(record.name, record.address)] + (record.others if record.sent else [])
        for name, address in targets:
            if not address:
                continue
            person = people.setdefault(address, Person(address))
            (person.sent if record.sent else person.received).append(record)
            if not person.name and name.lower() != address:
                person.name = name
    for person in people.values():
        # What someone calls themselves beats what your address book called them.
        person.name = next((r.name for r in person.received if r.name), person.name)
    for address, entry in (notes or {}).items():
        person = people.setdefault(address, Person(address))
        person.nickname, person.note = entry.get("nickname", ""), entry.get("note", "")
    return {
        p.address: p for p in sorted(
            people.values(),
            key=lambda p: (-min(len(p.sent), len(p.received)), -len(p.sent), -p.count, p.address),
        )
    }


def load_notes(email: str) -> dict[str, dict[str, str]]:
    return {
        address: {k: v for k, v in entry.items() if isinstance(v, str)}
        for address, entry in localdata.load("people", email).items() if isinstance(entry, dict)
    }


@locked()
def save_note(email: str, address: str, nickname: str, note: str) -> None:
    notes = load_notes(email)
    if nickname or note:
        notes[address] = {"nickname": nickname, "note": note}
    else:
        notes.pop(address, None)
    localdata.save("people", email, notes)


def load(email: str) -> dict[str, Person]:
    scan = insights.load(email)
    return collect(scan.records if scan else [], load_notes(email))


def suggestions(people: dict[str, Person]) -> list[str]:
    """Completions for an address field, by name and by address."""
    known = [p for p in people.values() if p.human]
    return [
        text for p in known
        for text in ([p.mailto, p.address] if p.name else [p.address])
    ]


def waiting(records: list[Record], people: dict[str, Person], now: float) -> list[Record]:
    """The latest unanswered message from each person you've written to before."""
    latest: dict[str, Record] = {}
    for record in records:
        if record.thread not in latest or record.when > latest[record.thread].when:
            latest[record.thread] = record
    found: dict[str, Record] = {}
    for record in sorted(latest.values(), key=lambda r: r.when, reverse=True):
        person = people.get(record.address)
        if record.sent or record.bulk or not person or not person.sent:
            continue
        # A new message from you counts as an answer, even in another conversation.
        if person.sent[0].when > record.when or ROBOT.search(record.address):
            continue
        if WAITING[0] <= now - record.when <= WAITING[1]:
            found.setdefault(record.address, record)
    return list(found.values())


def usual_gap(person: Person) -> float:
    """Typical seconds between days you were in touch."""
    days = sorted({r.when // DAY for r in person.received + person.sent})
    gaps = [b - a for a, b in zip(days, days[1:])]
    return statistics.median(gaps) * DAY if gaps else 0


def losing_touch(people: dict[str, Person], now: float) -> list[Person]:
    """People you used to write with regularly, but haven't for unusually long."""
    found = []
    for person in people.values():
        if len(person.sent) < 2 or len(person.received) < 2 or not any(
            not r.bulk for r in person.received
        ):
            continue
        silence = now - person.last
        gap = usual_gap(person)
        if gap and silence > max(30 * DAY, 3 * gap):
            found.append((silence / max(gap, DAY), person))
    return [p for _, p in sorted(found, key=lambda item: -item[0])]
