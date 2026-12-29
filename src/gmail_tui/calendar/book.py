"""The user's calendar: their own events in calendar.ics, plus subscriptions."""

import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path

from icalendar import Calendar, vRecur
from icalendar import Event as Component

from gmail_tui import config
from gmail_tui.calendar import feeds
from gmail_tui.calendar.events import (
    DAY, Event, Occurrence, Source, all_day, from_component, in_order, instant, new_calendar,
    set_reminder, write,
)
from gmail_tui.calendar.words import until_text
from gmail_tui.jsonfile import locked

ONE, FOLLOWING, ALL = "one", "following", "all"


class BookError(Exception):
    """The calendar couldn't be read or changed. The message is shown as is."""


def _path() -> Path:
    return config.CONFIG_DIR / "calendar.ics"


def _same(a: date, b: date) -> bool:
    return all_day(a) == all_day(b) and instant(a) == instant(b)


def _original(component: Component) -> date | None:
    value = component.get("RECURRENCE-ID")
    return value.dt if value is not None else None


def _skipped(component: Component) -> list[date]:
    values = component.get("EXDATE", [])
    return [d.dt for v in (values if isinstance(values, list) else [values]) for d in v.dts]


def _skip(component: Component, dates: list[date]) -> None:
    component.pop("EXDATE", None)
    for value in dates:
        component.add("EXDATE", value)


class Book:
    """Blocking and thread-safe, so call it off the UI thread."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sources: dict[Path, tuple[tuple, Source]] = {}

    # --- reading ---

    @staticmethod
    def _read() -> Calendar:
        try:
            return Calendar.from_ical(_path().read_bytes())
        except FileNotFoundError:
            return new_calendar()
        except (OSError, ValueError) as error:
            raise BookError(f"Can't read {_path()}. Fix it or move it away. ({error})") from error

    def _source(self, path: Path, feed: str = "") -> Source | None:
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino, feed)
        known = self._sources.get(path)
        if known is None or known[0] != stamp:
            calendar = Calendar.from_ical(path.read_bytes()) if feed else self._read()
            known = self._sources[path] = stamp, Source(calendar, feed)
        return known[1]

    def between(self, start: date, end: date) -> list[Occurrence]:
        """What's on the days from start up to, not including, end."""
        with self._lock:
            sources = [self._source(_path())]
            for feed in feeds.load_feeds():
                try:
                    sources.append(self._source(feeds.cache_path(feed), feed.name))
                except (OSError, ValueError):
                    continue  # the next refresh replaces a damaged copy
            found = {}
            for source in filter(None, sources):
                for item in source.between(start, end):
                    # An event the user keeps may also be in a subscription.
                    found.setdefault((item.uid, instant(item.original)) if item.uid else id(item), item)
            return in_order(list(found.values()))

    def _components(self, calendar: Calendar, uid: str) -> list[Component]:
        return [c for c in calendar.walk("VEVENT") if str(c.get("UID", "")) == uid]

    def _find(self, calendar: Calendar, uid: str) -> tuple[Component, list[Component]]:
        """The main component of an event, and its changed occurrences."""
        found = self._components(calendar, uid)
        if not found:
            raise BookError("That event is no longer in your calendar.")
        main = next((c for c in found if _original(c) is None), found[0])
        return main, [c for c in found if c is not main]

    def find(self, uid: str) -> Event | None:
        """The user's own event with this id, as first entered."""
        with self._lock:
            found = self._components(self._read(), uid)
            return from_component(self._find(self._read(), uid)[0]) if found else None

    def components(self, uid: str) -> list[Component]:
        with self._lock:
            return self._components(self._read(), uid)

    # --- changing ---

    @contextmanager
    def _changing(self) -> Iterator[None]:
        """Another copy of the app may be changing the same file."""
        with self._lock:
            try:
                with locked():
                    yield
            except OSError as error:
                raise BookError(f"Couldn't save the calendar: {error}") from error

    def _save(self, calendar: Calendar) -> None:
        calendar.add_missing_timezones()
        try:
            feeds.write_private(_path(), calendar.to_ical())
        except OSError as error:
            raise BookError(f"Couldn't save the calendar: {error}") from error

    @staticmethod
    def _drop(calendar: Calendar, components: list[Component]) -> None:
        gone = {id(c) for c in components}
        calendar.subcomponents = [c for c in calendar.subcomponents if id(c) not in gone]

    def add(self, event: Event) -> str:
        with self._changing():
            calendar = self._read()
            component = write(event)
            calendar.add_component(component)
            self._save(calendar)
            return str(component["UID"])

    def update(self, uid: str, event: Event, original: date | None = None) -> None:
        """Change an event, or only the occurrence that was originally at `original`."""
        with self._changing():
            calendar = self._read()
            main, changed = self._find(calendar, uid)
            if original is not None and "RRULE" in main:
                target = next((c for c in changed if _same(_original(c), original)), None)
                if target is None:
                    target = main.copy(recursive=True)
                    for name in ("RRULE", "RDATE", "EXDATE", "EXRULE"):
                        target.pop(name, None)
                    target.add("RECURRENCE-ID", original)
                    calendar.add_component(target)
                write(replace(event, rrule=""), target)
            else:
                self._change_all(calendar, main, changed, event)
            self._save(calendar)

    def _change_all(self, calendar, main, changed, event: Event) -> None:
        before = from_component(main)
        write(event, main)
        if before.start == event.start and before.rrule == event.rrule:
            return
        # A weekly event that moves to another weekday is still the same series.
        rules = [re.sub(r";?BYDAY=\w\w(?=;|$)", "", r) for r in (before.rrule, event.rrule)]
        if rules[0] != rules[1] or all_day(before.start) != all_day(event.start):
            # The old exceptions don't match anything any more.
            self._drop(calendar, changed)
            main.pop("EXDATE", None)
            return
        # Moving a series moves its exceptions too, by clock time.
        after = from_component(main).start

        def moved(value: date) -> date:
            if all_day(value):
                return value + (after - before.start)
            wall = value.astimezone(before.start.tzinfo or after.tzinfo).replace(tzinfo=None)
            step = after.replace(tzinfo=None) - before.start.replace(tzinfo=None)
            return (wall + step).replace(tzinfo=after.tzinfo)

        _skip(main, [moved(d) for d in _skipped(main)])
        for component in changed:
            value = moved(_original(component))
            component.pop("RECURRENCE-ID")
            component.add("RECURRENCE-ID", value)

    def delete(self, uid: str, which: str = ALL, original: date | None = None) -> None:
        with self._changing():
            calendar = self._read()
            main, changed = self._find(calendar, uid)
            first = from_component(main).start
            if which == FOLLOWING and original is not None and instant(original) <= instant(first):
                which = ALL
            if which == ALL or original is None or "RRULE" not in main:
                self._drop(calendar, [main, *changed])
            elif which == ONE:
                self._drop(calendar, [c for c in changed if _same(_original(c), original)])
                _skip(main, [*_skipped(main), original])
            else:
                self._drop(calendar, [
                    c for c in changed if instant(_original(c)) >= instant(original)
                ])
                rule = main["RRULE"]
                rule.pop("COUNT", None)
                rule.pop("UNTIL", None)
                last = original if all_day(original) else original.astimezone(first.tzinfo).date()
                rule.update(vRecur.from_ical(until_text(last - DAY, first)))
            self._save(calendar)

    def put(self, components: list[Component], zones: list[Component], remind: int | None) -> None:
        """Store events that came from elsewhere, replacing older copies of them."""
        with self._changing():
            calendar = self._read()
            uid = str(components[0]["UID"])
            old = self._components(calendar, uid)
            if all(_original(c) is not None for c in components):
                # Only some occurrences were sent; leave the others.
                times = [_original(c) for c in components]
                old = [
                    c for c in old
                    if _original(c) is not None and any(_same(_original(c), t) for t in times)
                ]
            self._drop(calendar, old)
            known = {str(z.get("TZID")) for z in calendar.walk("VTIMEZONE")}
            for item in zones:
                if str(item.get("TZID")) not in known:
                    calendar.add_component(item)
            for component in components:
                component = component.copy(recursive=True)
                set_reminder(component, None if all_day(component.start) else remind)
                calendar.add_component(component)
            self._save(calendar)
