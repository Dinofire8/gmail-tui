"""Reminders, the "next up" line, and keeping subscriptions fresh."""

from datetime import datetime, timedelta

from rich.text import Text
from textual.widgets import Static

from gmail_tui.auth import AuthError
from gmail_tui.calendar import events, feeds, words
from gmail_tui.calendar.book import Book, BookError
from gmail_tui.calendar.events import DAY, Occurrence, instant
from gmail_tui.tui.tasks import in_thread

TICK = 20
REFRESH = 30 * 60
AHEAD = 8  # days to look for reminders and the next event


def due(items: list[Occurrence], now: datetime, since: datetime, default: int) -> list[Occurrence]:
    """Events whose reminder should have been shown by now and that haven't started.

    Reminders from before the app started are only shown if the event is close,
    so a day-ahead reminder doesn't come back with every launch.
    """
    found = []
    for item in items:
        minutes = item.remind if item.remind is not None or not item.feed or item.all_day else default
        if minutes is None:
            continue
        start = instant(item.start)
        moment = start - timedelta(minutes=minutes)
        missed = instant(since) - moment > timedelta(minutes=5)
        if moment <= instant(now) < start + timedelta(minutes=1) and (
            not missed or start - instant(now) <= timedelta(minutes=30)
        ):
            found.append(item)
    return found


def next_up(items: list[Occurrence], now: datetime) -> Text:
    current = [o for o in items if not o.all_day and instant(o.start) <= instant(now) < instant(o.end)]
    ahead = [o for o in items if not o.all_day and instant(o.start) > instant(now)]
    today = [o for o in items if o.all_day and o.on(now.date())]
    text = Text(no_wrap=True, overflow="ellipsis")
    if current:
        item = current[-1]
        text.append("Now   ", "bold")
        text.append(f"{words.titled(item.title)} · until {item.end:%H:%M}")
    elif today and not (ahead and ahead[0].start.date() == now.date()):
        text.append("Today ", "bold")
        text.append(words.titled(today[0].title))
    if ahead:
        item = min(ahead, key=lambda o: instant(o.start))
        text.append("\n" if text else "")
        text.append("Next  ", "bold")
        text.append(f"{words.titled(item.title)} · {words.distance(item.start, now)}")
        if item.start.date() != now.date() or (instant(item.start) - instant(now)).total_seconds() >= 3600:
            text.append(f" at {item.start:%H:%M}")
        if item.location and "://" not in item.location:
            text.append(f" · {item.location}", "dim")
    return text


class NextUp(Static):
    """What's on now and next, on the home screen."""

    def on_mount(self) -> None:
        self.display = False
        self.app.calendar_watch.tick()


class CalendarWatch:
    def __init__(self, app) -> None:
        self.app = app
        self.book = Book()
        self.since = events.now()
        self.told: set[tuple] = set()
        self.problems: dict[str, str] = {}  # why a subscription couldn't be updated, by its id
        self.warned = False

    def start(self) -> None:
        self.app.set_interval(TICK, self.tick)
        self.app.set_interval(REFRESH, self.refresh_soon)
        self.refresh_soon()

    def tick(self) -> None:
        self.app.run_worker(self.check, group="calendar-check", exclusive=True)

    def refresh_soon(self) -> None:
        self.app.run_worker(self.refresh, group="calendar-refresh", exclusive=True)

    async def check(self) -> None:
        now = events.now()
        try:
            items = await in_thread(self.book.between, now.date(), now.date() + AHEAD * DAY)
        except (BookError, OSError) as error:
            if not self.warned:
                self.warned = True
                self.app.notify(str(error), title="Calendar", severity="warning", markup=False)
            return
        self.warned = False
        cfg = self.app.cfg["calendar"]
        if cfg["reminders"]:
            for item in due(items, now, self.since, cfg["remind_minutes"]):
                key = (item.uid, instant(item.start))
                if key not in self.told:
                    self.told.add(key)
                    self._remind(item, now)
        text = next_up(items, now)
        for screen in self.app.screen_stack:
            for widget in screen.query(NextUp):
                widget.display = bool(text)
                widget.update(text)

    def _remind(self, item: Occurrence, now: datetime) -> None:
        body = words.when(item.start, item.end, now.date())
        self.app.notify(
            f"{body}\n{item.location}" if item.location else body,
            title=Text(f"⏰ {item.title} {words.distance(item.start, now)}").markup,
            timeout=30, markup=False,
        )

    async def refresh(self) -> None:
        for feed in await in_thread(feeds.load_feeds):
            try:
                await in_thread(feeds.refresh, feed)
                self.problems.pop(feed.id, None)
            except (feeds.FeedError, AuthError) as error:
                self.problems[feed.id] = str(error)
            except OSError:
                self.problems[feed.id] = "Couldn't save its copy on this computer."
        self.tick()
