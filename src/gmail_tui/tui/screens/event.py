"""Adding, showing and changing one event."""

import re
import webbrowser
from dataclasses import replace
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from rich.highlighter import Highlighter
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (
    Button, Footer, Header, Input, Label, Select, Static, Switch, TextArea,
)

from gmail_tui.calendar import events, quickadd, words
from gmail_tui.calendar.events import DAY, Event, Occurrence, all_day
from gmail_tui.models import URL
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.tasks import in_thread

HINT = 'Try "lunch with Sam fri 1pm for 90m at Luigi\'s" or "standup every weekday 9:30"'
REPEATS = [
    ("Never", ""), ("Every day", "FREQ=DAILY"), ("Every weekday", words.WEEKDAYS),
    ("Every week", "FREQ=WEEKLY"), ("Every 2 weeks", "FREQ=WEEKLY;INTERVAL=2"),
    ("Every month", "FREQ=MONTHLY"), ("Every year", "FREQ=YEARLY"),
]
REMIND = [
    ("No reminder", -1), ("When it starts", 0), ("5 minutes before", 5), ("10 minutes before", 10),
    ("30 minutes before", 30), ("1 hour before", 60), ("1 day before", 1440),
]
MEETING = re.compile(r"zoom\.us|meet\.google\.com|teams\.(?:microsoft|live)\.com|webex\.com|whereby\.com|meet\.jit\.si")


def meeting_link(*texts: str) -> str:
    """A link to join a call, or else the first link."""
    links = [url.rstrip(".,;:!?)]}'*") for text in texts for url in URL.findall(text)]
    return next((u for u in links if MEETING.search(urlsplit(u).netloc)), links[0] if links else "")


class Understood(Highlighter):
    """Colors the parts of the text that were recognised."""

    STYLES = {"date": "bold cyan", "time": "bold green", "repeat": "bold magenta", "place": "bold yellow", "title": "bold"}

    def highlight(self, text: Text) -> None:
        for start, end, kind in quickadd.parse(text.plain, events.now()).spans:
            text.stylize(self.STYLES[kind], start, end)


class QuickAdd(ModalScreen[Event | None]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel"), ("ctrl+o", "details", "More details")]

    def __init__(self, day: date, text: str = "") -> None:
        super().__init__()
        self.day = day
        self.text = text
        self.parsed = quickadd.Parsed()
        self.saving = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="quick-add"):
            yield Label("New event")
            yield Input(self.text, id="quick", highlighter=Understood(), max_length=300, select_on_focus=False)
            yield Static(id="quick-preview", markup=False)
            yield Static(id="quick-clash", markup=False)
            yield Static("Enter saves · Ctrl+O for all the details · Esc cancels", id="quick-help")

    def on_mount(self) -> None:
        self.query_one("#quick", Input).cursor_position = 0
        self._preview()

    @on(Input.Changed, "#quick")
    def _preview(self) -> None:
        now = events.now()
        text = self.query_one("#quick", Input).value
        self.parsed = parsed = quickadd.parse(text, now, self.app.cfg["calendar"]["remind_minutes"], self.day)
        preview = Text()
        if not text.strip():
            preview.append(HINT, "dim")
            if self.day != now.date():
                preview.append(f"\nGoes on {words.short_day(self.day, now.date())} unless you name a day.", "dim")
        else:
            if event := parsed.event:
                preview.append(f"{words.titled(event.title) or '…'}\n", "bold")
                preview.append(words.when(event.start, event.end, now.date()))
                preview.append(f" · {words.distance(event.start, now)}\n", "dim")
                if event.location:
                    preview.append(f"at {event.location}\n")
                if event.rrule:
                    preview.append(f"↻ {words.repeats(event.rrule, now.date())}\n")
            if parsed.guessed:
                preview.append(f"{parsed.guessed}\n", "italic")
            if parsed.problem:
                preview.append(f"{parsed.problem}\n", "dim" if parsed.event is None else "italic")
            preview.rstrip()
        self.query_one("#quick-preview", Static).update(preview)
        self._check_clash(parsed.event)

    @work(exclusive=True, group="clash")
    async def _check_clash(self, event: Event | None) -> None:
        widget = self.query_one("#quick-clash", Static)
        found = await clashes(self.app, event) if event else []
        widget.display = bool(found)
        widget.update(clash_text(found))

    @on(Input.Submitted, "#quick")
    def _submitted(self) -> None:
        self._save()

    @work
    async def _save(self) -> None:
        self._preview()  # what's saved is always what the text says now
        event = self.parsed.event
        if self.saving:
            return
        if event is None or self.parsed.problem:
            self.notify(self.parsed.problem, severity="warning", markup=False)
            return
        self.saving = True
        try:
            await in_thread(self.app.calendar_watch.book.add, event)
        except Exception as error:
            self.notify(str(error), severity="error", timeout=10, markup=False)
            return
        finally:
            self.saving = False
        self.app.notify(f"Added {event.title}", timeout=3, markup=False)
        self.dismiss(event)

    @work
    async def action_details(self) -> None:
        event = self.parsed.event or blank(self.day, self.query_one("#quick", Input).value.strip())
        saved = await self.app.push_screen_wait(EventForm(event))
        if saved:
            self.dismiss(saved)


def blank(day: date, title: str = "") -> Event:
    """An hour on that day, from the next full hour."""
    now = events.now()
    start = datetime(day.year, day.month, day.day, min(now.hour + 1, 23), tzinfo=now.tzinfo)
    return Event(title, start, events.later(start, timedelta(hours=1)), remind=10)


async def clashes(app, event: Event) -> list[Occurrence]:
    """What the user already has at the time of a new event."""
    if all_day(event.start):
        return []
    start, end = events.localize(event.start), events.localize(event.end)
    try:
        items = await in_thread(app.calendar_watch.book.between, start.date(), end.date() + DAY)
    except Exception:
        return []
    return [
        o for o in items
        if not o.all_day and not o.free and o.uid != (event.uid or None) and o.overlaps(start, end)
    ]


def clash_text(found: list[Occurrence]) -> str:
    names = [f"{o.title} ({o.start:%H:%M}–{o.end:%H:%M})" for o in found[:3]]
    more = f" and {len(found) - 3} more" if len(found) > 3 else ""
    return f"⚠ Overlaps with {', '.join(names)}{more}" if found else ""


class GoTo(ModalScreen[date | None]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Go to date")
            yield Input(placeholder="next fri, 3 mar, in 2 weeks, 2027-01-31", max_length=100)
            yield Static(id="quick-preview", markup=False)

    def _date(self, text: str) -> date | None:
        return quickadd.find_date(text, events.now())

    @on(Input.Changed)
    def _preview(self, event: Input.Changed) -> None:
        day, today = self._date(event.value), events.now().date()
        self.query_one(Static).update(
            f"{words.long_day(day, today)} · {words.day_distance(day, today)}" if day else ""
        )

    @on(Input.Submitted)
    def _go(self, event: Input.Submitted) -> None:
        if day := self._date(event.value):
            self.dismiss(day)
        else:
            self.notify("That isn't a date I know", severity="warning")


class EventCard(ModalScreen[str | None]):
    """Everything about one event. Returns "edit", "delete" or None."""

    BINDINGS = [
        ("escape", "dismiss(None)", "Close"), ("e", "choose('edit')", "Edit"),
        ("d", "choose('delete')", "Delete"), ("o", "link", "Open link"),
    ]

    def __init__(self, item: Occurrence, rule: str = "") -> None:
        super().__init__()
        self.item = item
        self.rule = rule
        self.link = meeting_link(item.location, item.notes)

    def compose(self) -> ComposeResult:
        item, now = self.item, events.now()
        text = Text().append(f"{words.titled(item.title)}\n", "bold")
        text.append(words.when(item.start, item.end, now.date()))
        text.append(f" · {words.distance(item.start, now)}\n", "dim")
        if item.repeats:
            text.append(f"↻ {words.repeats(self.rule, now.date()) or 'repeats'}\n")
        if item.tentative:
            text.append("You answered maybe\n", "italic")
        if item.location:
            text.append(f"at {item.location}\n")
        if item.remind is not None:
            text.append(f"Reminder {f'{words.span(item.remind)} before' if item.remind else 'when it starts'}\n", "dim")
        if item.feed:
            text.append(f"From {item.feed}, which is read-only\n", "dim")
        with Vertical(classes="dialog"):
            yield Static(text, markup=False)
            if item.notes:
                with VerticalScroll(id="card-notes"):
                    yield Static(Text(item.notes), markup=False)
            if self.link:
                # The real host, so a link can't pretend to be something else.
                yield Static(Text(f"o opens a link on {urlsplit(self.link).hostname or self.link}", "dim"), markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Close", id="close")
                if not item.feed:
                    yield Button("Edit", id="edit", variant="primary")
                    yield Button("Delete", id="delete", variant="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None if event.button.id == "close" else event.button.id)

    def action_choose(self, choice: str) -> None:
        if not self.item.feed:
            self.dismiss(choice)

    def action_link(self) -> None:
        if self.link:
            webbrowser.open(self.link)


def read_moment(text: str, whole_day: bool, base: date | None = None) -> date:
    """A day, or a day and time, as typed in the form."""
    now = events.now()
    text = text.strip()
    if base is not None and re.fullmatch(r"\d{1,2}(:\d\d)?\s*([ap]m)?", text, re.IGNORECASE):
        text = f"{base} {text if ':' in text or text[-1:].lower() == 'm' else text + ':00'}"
    if match := re.fullmatch(r"(\d{4}-\d\d?-\d\d?)[ T]+(\d{1,2}):(\d\d)", text):
        year, month, day = map(int, match[1].split("-"))
        try:
            value = datetime(year, month, day, int(match[2]), int(match[3]), tzinfo=now.tzinfo)
        except ValueError:
            raise ValueError(f"{text} doesn't exist.") from None
    else:
        parsed = quickadd.parse(f'"x" {text}', now)
        if parsed.event is None or parsed.event.rrule or parsed.event.location:
            raise ValueError(f"“{text}” isn't a date I know. Use one like {now:%Y-%m-%d %H:%M}.")
        value = parsed.event.start
    if whole_day:
        return value if all_day(value) else value.date()
    if all_day(value):
        raise ValueError("Add a time, such as 13:00.")
    # Go through UTC to move times that the clock change skips.
    return events.localize(value.astimezone(events.UTC))


def write_moment(value: date) -> str:
    value = events.localize(value)
    return f"{value}" if all_day(value) else f"{value:%Y-%m-%d %H:%M}"


class EventForm(Screen[Event | None]):
    BINDINGS = [("ctrl+s", "save", "Save"), ("escape", "close", "Cancel")]

    def __init__(self, event: Event, original: date | None = None, existing: bool = False) -> None:
        super().__init__()
        self.event = event
        self.original = original
        self.existing = existing
        self.saving = False

    def compose(self) -> ComposeResult:
        event, today = self.event, events.now().date()
        repeats, remind = list(REPEATS), list(REMIND)
        if event.rrule not in [value for _, value in repeats]:
            text = words.repeats(event.rrule, today)
            repeats.append((text[:1].upper() + text[1:], event.rrule))
        minutes = -1 if event.remind is None else event.remind
        if minutes not in [value for _, value in remind]:
            remind.append((f"{words.span(minutes)} before", minutes))
        whole = all_day(event.start)
        yield Header()
        with VerticalScroll(id="event-form", can_focus=False):
            with Horizontal(classes="field"):
                yield Label("Title")
                yield Input(event.title, id="event-title", max_length=300)
            with Horizontal(classes="field"):
                yield Label("All day")
                yield Switch(whole, id="event-all-day")
            with Horizontal(classes="field"):
                yield Label("Starts")
                yield Input(write_moment(event.start), id="event-start", max_length=60)
            with Horizontal(classes="field"):
                yield Label("Ends")
                yield Input(write_moment(event.end - DAY if whole else event.end), id="event-end", max_length=60)
            yield Static(id="event-when", markup=False)
            if self.original is None:
                with Horizontal(classes="field"):
                    yield Label("Repeats")
                    yield Select(repeats, value=event.rrule, allow_blank=False, id="event-repeats")
            with Horizontal(classes="field"):
                yield Label("Place")
                yield Input(event.location, id="event-place", max_length=500)
            with Horizontal(classes="field"):
                yield Label("Reminder")
                yield Select(remind, value=minutes, allow_blank=False, id="event-remind")
            with Horizontal(classes="field"):
                yield Label("Notes")
                yield TextArea(event.notes, id="event-notes")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Change event" if self.existing else "New event"
        self.before = self._values()
        self.start_text = self.query_one("#event-start", Input).value
        self.query_one("#event-title").focus()
        self._describe()

    def _values(self) -> tuple:
        def value(name):
            return self.query_one(f"#event-{name}").value
        return (
            value("title").strip(), value("all-day"), value("start").strip(), value("end").strip(),
            value("repeats") if self.original is None else "", value("place").strip(),
            value("remind"), self.query_one("#event-notes", TextArea).text.strip(),
        )

    def _read(self) -> Event:
        """The event as entered. Raises ValueError if it doesn't make sense."""
        title, whole, start_text, end_text, rule, place, remind, notes = self._values()
        if (whole, start_text, end_text) == self.before[1:4]:
            start, end = self.event.start, self.event.end  # keeps the time zone it was made in
        else:
            start = read_moment(start_text, whole)
            if whole:
                end = (read_moment(end_text, True) if end_text else start) + DAY
            elif end_text:
                end = read_moment(end_text, False, start.date())
            else:
                end = events.later(start, timedelta(hours=1))
            if events.instant(end) < events.instant(start) or whole and end <= start:
                raise ValueError("It ends before it starts.")
        if rule and (rule != self.event.rrule or start != self.event.start):
            rule, move = words.fit(rule, start)
            start, end = start + move, end + move
        return replace(
            self.event, title=title, start=start, end=end, rrule=rule, location=place,
            remind=None if remind < 0 else remind, notes=notes,
        )

    @on(Input.Changed)
    @on(Switch.Changed)
    @on(Select.Changed)
    def _describe(self) -> None:
        if not hasattr(self, "before"):
            return
        today, text = events.now().date(), Text()
        try:
            event = self._read()
            text.append(words.when(event.start, event.end, today))
            if event.rrule:
                text.append(f" · ↻ {words.repeats(event.rrule, today)}")
        except (ValueError, OverflowError) as error:
            text.append(str(error), "italic")
        self.query_one("#event-when", Static).update(text)

    @on(Switch.Changed, "#event-all-day")
    def _switch(self, event: Switch.Changed) -> None:
        """Rewrite the times in the form that now applies."""
        start, end = self.query_one("#event-start", Input), self.query_one("#event-end", Input)
        for box, hour in ((start, 9), (end, 10)):
            text = box.value.strip()
            if event.value and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", text):
                box.value = text[:10]
            elif not event.value and re.fullmatch(r"\d{4}-\d\d-\d\d", text):
                box.value = f"{text} {hour:02}:00"

    @on(Input.Blurred, "#event-start")
    def _keep_length(self) -> None:
        """Moving the start moves the end along with it."""
        box, end = self.query_one("#event-start", Input), self.query_one("#event-end", Input)
        whole = self.query_one("#event-all-day", Switch).value
        try:
            old, new = read_moment(self.start_text, whole), read_moment(box.value, whole)
            finish = read_moment(end.value, whole, None if whole else old.date())
        except (ValueError, OverflowError):
            return
        if new != old:
            end.value = write_moment(
                finish + (new - old) if whole
                else events.later(new, finish.astimezone(events.UTC) - old.astimezone(events.UTC))
            )
        self.start_text = box.value

    @on(Input.Submitted)
    def _next_field(self) -> None:
        self.focus_next()

    @work
    async def action_save(self) -> None:
        if self.saving:
            return
        self._keep_length()
        try:
            event = self._read()
        except (ValueError, OverflowError) as error:
            self.notify(str(error), severity="error", markup=False)
            self.query_one("#event-start").focus()
            return
        if not event.title:
            self.notify("Give it a title.", severity="error")
            self.query_one("#event-title").focus()
            return
        book = self.app.calendar_watch.book
        self.saving = True
        try:
            if self.existing:
                await in_thread(book.update, event.uid, event, self.original)
            else:
                await in_thread(book.add, event)
        except Exception as error:
            self.notify(str(error), severity="error", timeout=10, markup=False)
            return
        finally:
            self.saving = False
        self.app.notify("Saved", timeout=2)
        self.dismiss(event)

    @work
    async def action_close(self) -> None:
        if self._values() == self.before or await self.app.push_screen_wait(
            Confirm("Discard your changes?", "Discard")
        ):
            self.dismiss(None)
