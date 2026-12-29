"""Invitations that arrive by email (iTIP, RFC 5546)."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage

from icalendar import Calendar, vCalAddress
from icalendar import Event as Component

from gmail_tui.accounts import Account
from gmail_tui.calendar.events import PRODID, Event, from_component, localize
from gmail_tui.compose import Draft, build_message
from gmail_tui.models import Email, clean

MAX_SIZE = 256 * 1024
ADDRESS = re.compile(r"[^\s,;:<>()\[\]\"\\@]+@[^\s,;:<>()\[\]\"\\@]+")
ANSWERS = {  # reply status: (what the subject says, what the message says)
    "ACCEPTED": ("Accepted", "accepted"),
    "TENTATIVE": ("Maybe", "tentatively accepted"),
    "DECLINED": ("Declined", "declined"),
}


@dataclass(frozen=True)
class Person:
    address: str
    name: str = ""
    status: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} <{self.address}>" if self.name else self.address


@dataclass
class Invite:
    method: str  # REQUEST, CANCEL, REPLY, or PUBLISH for a plain event
    event: Event
    sequence: int
    organizer: Person | None
    attendees: list[Person]
    one_of_series: bool = False
    components: list[Component] = field(default_factory=list, repr=False)
    zones: list[Component] = field(default_factory=list, repr=False)


def _person(value) -> Person | None:
    address = re.sub(r"^mailto:", "", str(value).strip(), flags=re.IGNORECASE)
    if not ADDRESS.fullmatch(address):
        return None  # it could otherwise add recipients to the reply
    params = getattr(value, "params", {})
    return Person(address, clean(str(params.get("CN", ""))), str(params.get("PARTSTAT", "")).upper())


def _all(component: Component, name: str) -> list:
    value = component.get(name, [])
    return value if isinstance(value, list) else [value]


def sequence(component: Component) -> int:
    try:
        return int(component.get("SEQUENCE", 0))
    except (TypeError, ValueError):
        return 0


def read(text: str) -> Invite | None:
    """The event in a calendar part, or None if there's nothing usable."""
    if len(text) > MAX_SIZE:
        return None
    try:
        calendar = Calendar.from_ical(text)
        events = [c for c in calendar.walk("VEVENT") if c.get("UID")]
        # A message is about one event; more of them are changed occurrences.
        events = [c for c in events if str(c["UID"]) == str(events[0]["UID"])]
        main = next((c for c in events if "RECURRENCE-ID" not in c), events[0])
        event = from_component(main)
        localize(event.start), localize(event.end)
        organizers = _all(main, "ORGANIZER")
        return Invite(
            method=str(calendar.get("METHOD", "PUBLISH")).upper(),
            event=event,
            sequence=sequence(main),
            organizer=_person(organizers[0]) if organizers else None,
            attendees=[p for p in map(_person, _all(main, "ATTENDEE")) if p],
            one_of_series="RECURRENCE-ID" in main,
            components=[main, *(c for c in events if c is not main)],
            zones=calendar.walk("VTIMEZONE"),
        )
    except Exception:  # mail can hold anything
        return None


def find(emails: list[Email]) -> Invite | None:
    """The newest invitation in a conversation."""
    return next((i for e in emails for text in e.calendars if (i := read(text))), None)


def _plain(address: str) -> str:
    """Gmail ignores dots and anything after a plus."""
    name, _, domain = address.lower().rpartition("@")
    if domain in ("gmail.com", "googlemail.com"):
        name, domain = name.partition("+")[0].replace(".", ""), "gmail.com"
    return f"{name}@{domain}"


def me(invite: Invite, email: str) -> Person | None:
    """The user's own entry in the guest list."""
    return next((p for p in invite.attendees if _plain(p.address) == _plain(email)), None)


def is_mine(invite: Invite, email: str) -> bool:
    return invite.organizer is not None and _plain(invite.organizer.address) == _plain(email)


def answered(invite: Invite, email: str, answer: str) -> list[Component]:
    """The events as they should be stored, with the user's answer in them."""
    person = me(invite, email)
    stored = []
    for component in invite.components:
        component = component.copy(recursive=True)
        for value in _all(component, "ATTENDEE"):
            entry = _person(value)
            if entry and person and entry.address == person.address:
                value.params["PARTSTAT"] = answer
        if str(component.get("STATUS", "")).upper() != "CANCELLED":
            component.pop("STATUS", None)
            component.add("STATUS", "TENTATIVE" if answer == "TENTATIVE" else "CONFIRMED")
        stored.append(component)
    return stored


def reply(invite: Invite, account: Account, answer: str) -> EmailMessage:
    """The message that tells the organizer. It answers for the user only."""
    if invite.organizer is None:
        raise ValueError("This invitation doesn't say who to answer.")
    person = me(invite, account.email)
    address = person.address if person else account.email
    main = invite.components[0]

    component = Component()
    component.add("UID", str(main["UID"]))
    component.add("DTSTAMP", datetime.now(UTC))
    component.add("SEQUENCE", invite.sequence)
    for name in ("DTSTART", "DTEND", "DURATION", "RECURRENCE-ID"):
        if name in main:
            component[name] = main[name]
    component.add("SUMMARY", invite.event.title)
    component["ORGANIZER"] = _all(main, "ORGANIZER")[0]
    attendee = vCalAddress(f"mailto:{address}")
    if account.name:
        attendee.params["CN"] = account.name
    attendee.params["PARTSTAT"] = answer
    component.add("ATTENDEE", attendee)

    calendar = Calendar()
    calendar.add("PRODID", PRODID)
    calendar.add("VERSION", "2.0")
    calendar.add("METHOD", "REPLY")
    for item in invite.zones:
        calendar.add_component(item)
    calendar.add_component(component)
    calendar.add_missing_timezones()

    label, verb = ANSWERS[answer]
    message = build_message(account, Draft(
        to=invite.organizer.address,
        subject=f"{label}: {invite.event.title}",
        body=f"{account.name or address} has {verb} this invitation.\n",
    ))
    message.add_alternative(
        calendar.to_ical().decode(), subtype="calendar", charset="utf-8", cte="base64",
        params={"method": "REPLY"},
    )
    return message

