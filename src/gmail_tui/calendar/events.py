"""Events, and turning iCalendar data into them.

Timed events are aware datetimes. All-day events are plain dates, with an end
date that is the day after the last one, as in iCalendar.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, available_timezones

import recurring_ical_events
import tzlocal
from icalendar import Alarm, Calendar, vRecur
from icalendar import Event as Component

from gmail_tui.models import clean

DAY = timedelta(days=1)
PRODID = "-//gmail-tui//calendar//EN"
BUSY = (0, 1, 120, 240, 360)  # minutes at which a day gets a darker shade


def zone():
    """The time zone of this computer."""
    try:
        return tzlocal.get_localzone()
    except Exception:  # a broken TZ setting
        return ZoneInfo("UTC")


def now() -> datetime:
    return datetime.now(zone())


def all_day(value: date) -> bool:
    return not isinstance(value, datetime)


def localize(value: date) -> date:
    """A time in the local zone. Times without a zone mean local time."""
    if all_day(value):
        return value
    return value.replace(tzinfo=zone()) if value.tzinfo is None else value.astimezone(zone())


def instant(value: date) -> datetime:
    """A moment to sort and compare by. A date is its local midnight."""
    if all_day(value):
        value = datetime.combine(value, time(), zone())
    return localize(value).astimezone(UTC)


def later(value: datetime, delta: timedelta) -> datetime:
    """Add elapsed time, which differs from clock time when the clocks change."""
    return (value.astimezone(UTC) + delta).astimezone(value.tzinfo)


@dataclass(frozen=True)
class Event:
    title: str
    start: date
    end: date
    location: str = ""
    notes: str = ""
    rrule: str = ""
    remind: int | None = None  # minutes before the start
    uid: str = ""


@dataclass(frozen=True)
class Occurrence:
    """One appearance of an event, in local time."""

    title: str
    start: date
    end: date
    location: str = ""
    notes: str = ""
    uid: str = ""
    feed: str = ""  # name of the subscription, or empty for the user's own
    repeats: bool = False
    original: date | None = None  # which one of a repeating event this is
    remind: int | None = None
    tentative: bool = False
    free: bool = False  # doesn't take up time

    @property
    def all_day(self) -> bool:
        return all_day(self.start)

    @property
    def last_day(self) -> date:
        if self.all_day:
            return self.end - DAY
        if self.end > self.start and self.end.time() == time():
            return self.end.date() - DAY
        return self.end.date()

    @property
    def first_day(self) -> date:
        return self.start if self.all_day else self.start.date()

    def on(self, day: date) -> bool:
        return self.first_day <= day <= self.last_day

    def overlaps(self, start: date, end: date) -> bool:
        return instant(self.start) < instant(end) and instant(self.end) > instant(start)


def _text(component: Component, name: str, multiline: bool = False) -> str:
    value = component.get(name, "")
    if isinstance(value, list):
        value = value[0]
    return clean(str(value), multiline).strip()


def times(component: Component) -> tuple[date, date]:
    start = component.start
    try:
        end = component.end
    except Exception:
        end = start
    if all_day(start) != all_day(end):
        end = start
    if all_day(start):
        return start, max(end, start + DAY)
    return start, end if instant(end) >= instant(start) else start


def reminder(component: Component) -> int | None:
    for alarm in component.walk("VALARM"):
        trigger = getattr(alarm.get("TRIGGER"), "dt", None)
        if isinstance(trigger, timedelta) and trigger <= timedelta():
            return round(-trigger.total_seconds() / 60)
    return None


def _rule(component: Component) -> str:
    rule = component.get("RRULE", "")
    if isinstance(rule, list):
        rule = rule[0]
    return rule.to_ical().decode() if rule else ""


def from_component(component: Component) -> Event:
    start, end = times(component)
    return Event(
        title=_text(component, "SUMMARY") or "(no title)",
        start=start,
        end=end,
        location=_text(component, "LOCATION"),
        notes=_text(component, "DESCRIPTION", True),
        rrule=_rule(component),
        remind=reminder(component),
        uid=str(component.get("UID", "")),
    )


def _storable(value: date) -> date:
    """Zones without a standard name would mean nothing in the file, so use UTC."""
    if all_day(value) or getattr(value.tzinfo, "key", None) in available_timezones():
        return value
    return localize(value).astimezone(UTC)


def _put(component: Component, name: str, value) -> None:
    component.pop(name, None)
    if value:
        component.add(name, value)


def set_reminder(component: Component, minutes: int | None) -> None:
    component.subcomponents = [c for c in component.subcomponents if c.name != "VALARM"]
    if minutes is not None:
        alarm = Alarm()
        alarm.add("ACTION", "DISPLAY")
        alarm.add("DESCRIPTION", "Reminder")
        alarm.add("TRIGGER", timedelta(minutes=-minutes))
        component.add_component(alarm)


def write(event: Event, component: Component | None = None) -> Component:
    """Put an event's fields in a component, keeping whatever else it holds."""
    if component is None:
        component = Component()
        component.add("UID", event.uid or f"{uuid.uuid4()}@gmail-tui")
    old = from_component(component) if "DTSTART" in component else None
    if old is None or (old.start, old.end) != (event.start, event.end):
        component.pop("DURATION", None)
        _put(component, "DTSTART", _storable(event.start))
        _put(component, "DTEND", _storable(event.end))
    if old is None or old.rrule != event.rrule:
        _put(component, "RRULE", vRecur.from_ical(event.rrule) if event.rrule else None)
    _put(component, "SUMMARY", event.title)
    _put(component, "LOCATION", event.location)
    _put(component, "DESCRIPTION", event.notes)
    if old is None or old.remind != event.remind:
        set_reminder(component, event.remind)
    _put(component, "DTSTAMP", datetime.now(UTC))
    return component


def new_calendar() -> Calendar:
    calendar = Calendar()
    calendar.add("PRODID", PRODID)
    calendar.add("VERSION", "2.0")
    return calendar


def _too_often(component: Component) -> bool:
    """Rules that would repeat without a sensible limit, as in a hostile file."""
    rules = component.get("RRULE")
    if not rules:
        return False
    for rule in rules if isinstance(rules, list) else [rules]:
        if str(rule.get("FREQ", [""])[0]).upper() not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
            return True
        if len(rule.get("BYHOUR", "1")) * len(rule.get("BYMINUTE", "1")) > 24 or "BYSECOND" in rule:
            return True
    return component.start.year < 1900


class Source:
    """One calendar, ready to be asked what happens when."""

    def __init__(self, calendar: Calendar, feed: str = "") -> None:
        self.feed = feed
        self.repeating: set[str] = set()
        self.head = Calendar()
        for name in ("PRODID", "VERSION", "X-WR-TIMEZONE"):
            if name in calendar:
                self.head[name] = calendar[name]
        self.head.subcomponents = calendar.walk("VTIMEZONE")
        self.series: dict[str, list[Component]] = {}
        for component in calendar.walk("VEVENT"):
            try:
                for moment in times(component):
                    instant(moment)
                if _too_often(component):
                    component = component.copy(recursive=True)
                    component.pop("RRULE")
            except Exception:
                continue  # no usable start
            uid = str(component.get("UID", ""))
            if "RRULE" in component or "RDATE" in component:
                self.repeating.add(uid)
            self.series.setdefault(uid, []).append(component)
        self.query = None

    def _query(self, uids: list[str]):
        calendar = self.head.copy()
        calendar.subcomponents = [*self.head.subcomponents, *(c for u in uids for c in self.series[u])]
        return recurring_ical_events.of(calendar, skip_bad_series=True)

    def _find(self, start: date, end: date) -> list[Component]:
        try:
            self.query = self.query or self._query(list(self.series))
            return list(self.query.between(start, end))
        except Exception:
            self.query = None
        # Something in there can't be worked out. Leave out only that.
        found = []
        for uid in list(self.series):
            try:
                found += self._query([uid]).between(start, end)
            except Exception:
                del self.series[uid]
        return found

    def between(self, start: date, end: date) -> list[Occurrence]:
        """Everything on the days from start up to, not including, end."""
        found = []
        for component in self._find(start - DAY, end + DAY):
            try:
                item = self._occurrence(component)
            except Exception:
                continue  # one unreadable event shouldn't hide the rest
            if item.first_day < end and item.last_day >= start:
                found.append(item)
        return found

    def _occurrence(self, component: Component) -> Occurrence:
        event = from_component(component)
        original = component.get("RECURRENCE-ID")
        title, status = event.title, _text(component, "STATUS").upper()
        if status == "CANCELLED":
            raise ValueError
        return Occurrence(
            title=title,
            start=localize(event.start),
            end=localize(event.end),
            location=event.location,
            notes=event.notes,
            uid=event.uid,
            feed=self.feed,
            repeats=event.uid in self.repeating,
            original=original.dt if original is not None else event.start,
            remind=event.remind,
            tentative=status == "TENTATIVE",
            free=_text(component, "TRANSP").upper() == "TRANSPARENT",
        )


def in_order(items: list[Occurrence]) -> list[Occurrence]:
    return sorted(items, key=lambda o: (not o.all_day, instant(o.start), o.title.lower()))


def busy_spans(items: list[Occurrence], day: date) -> list[tuple[int, int]]:
    """The busy parts of a day, in minutes since midnight, merged where they overlap."""
    spans = []
    for item in items:
        if item.all_day or item.free or not item.on(day):
            continue
        start, end = item.start, item.end
        first = 0 if start.date() < day else start.hour * 60 + start.minute
        last = 1440 if end.date() > day else end.hour * 60 + end.minute
        if last > first:
            spans.append((first, last))
    merged: list[tuple[int, int]] = []
    for first, last in sorted(spans):
        if merged and first <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
        else:
            merged.append((first, last))
    return merged


def busy_minutes(items: list[Occurrence], day: date) -> int:
    return sum(last - first for first, last in busy_spans(items, day))


def heat(items: list[Occurrence], day: date) -> int:
    """How busy a day is, from 0 to 4. Anything at all counts as 1."""
    here = [o for o in items if o.on(day)]
    if not here:
        return 0
    minutes = max(1, busy_minutes(here, day))
    return sum(minutes >= step for step in BUSY[1:])
