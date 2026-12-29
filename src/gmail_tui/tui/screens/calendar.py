import calendar as months
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from rich.cells import set_cell_size
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events as ui
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui.calendar import events, words
from gmail_tui.calendar.book import ALL, FOLLOWING, ONE
from gmail_tui.calendar.events import DAY, Occurrence, busy_minutes, busy_spans, heat
from gmail_tui.tui.screens.calendar_feeds import FeedsScreen
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.event import EventCard, EventForm, GoTo, QuickAdd
from gmail_tui.tui.tasks import in_thread

SHADES = (0, 0.14, 0.28, 0.44, 0.62)  # how much of the main color each level of heat gets
AGENDA_DAYS = 14
WORKDAY = (9 * 60, 18 * 60)


def shades(app) -> list[tuple[Color, Color]]:
    """Background and text color for each level of heat."""
    colors = app.theme_variables
    base, full = Color.parse(colors["background"]), Color.parse(colors["primary"])
    found = [base.blend(full, amount) for amount in SHADES]
    return [(shade, shade.get_contrast_text(0.95)) for shade in found]


def style(background: Color, text: Color, **more) -> Style:
    return Style(bgcolor=background.rich_color, color=background.blend(text, text.a).rich_color, **more)


def free_slots(items: list[Occurrence], now, days: int = 7) -> list[tuple]:
    """Gaps of an hour or more in the coming working days."""
    found = []
    for day in (now.date() + n * DAY for n in range(days)):
        if day.weekday() > 4:
            continue
        opening, closing = WORKDAY
        if day == now.date():
            opening = max(opening, -(-(now.hour * 60 + now.minute) // 30) * 30)
        for first, last in [*busy_spans(items, day), (closing, closing)]:
            if min(first, closing) - opening >= 60:
                found.append((day, opening, min(first, closing)))
            opening = max(opening, -(-last // 15) * 15)
    return found


class MonthGrid(Widget, can_focus=True):
    """A month where busier days are darker."""

    class Picked(Message):
        def __init__(self, day: date) -> None:
            super().__init__()
            self.day = day

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.day = self.current = events.now().date()
        self.items: list[Occurrence] = []
        self.monday = True

    def show(self, day: date, items: list[Occurrence], monday: bool) -> None:
        self.day, self.items, self.monday = day, items, monday
        self.current = events.now().date()
        self.refresh()

    def weeks(self) -> list[list[date]]:
        return months.Calendar(0 if self.monday else 6).monthdatescalendar(self.day.year, self.day.month)

    def _sizes(self) -> tuple[int, int]:
        return max(3, self.size.width // 7), max(1, (self.size.height - 1) // len(self.weeks()))

    def render(self) -> Text:
        width, height = self._sizes()
        weeks, colors = self.weeks(), shades(self.app)
        text = Text(no_wrap=True, overflow="crop")
        for day in weeks[0]:
            name = f"{day:%A}" if width > 11 else f"{day:%a}" if width > 4 else f"{day:%a}"[:2]
            text.append(set_cell_size(f" {name}", width), "bold" if day.weekday() < 5 else "dim")
        for week in weeks:
            cells = [self._cell(day, width - 1, height, colors) for day in week]
            for line in range(height):
                text.append("\n")
                for cell in cells:
                    text.append_text(cell[line])
                    text.append(" ")
        return text

    def _cell(self, day: date, width: int, height: int, colors) -> list[Text]:
        here = [o for o in self.items if o.on(day)]
        inside = day.month == self.day.month
        background, color = colors[heat(here, day)]
        if day == self.day:
            background = Color.parse(self.app.theme_variables["accent"])
            color = background.get_contrast_text(0.95)
        plain = style(background, color, dim=not inside)
        # The number is marked as well as colored, so today is never only a color.
        number = f"[{day.day}]" if day == self.current else f" {day.day} "
        count = str(len(here)) if here else ""
        dots = "•" * len(here) if len(here) <= width - 6 else f"{count}•"
        head = number + dots.rjust(width - len(number) - 1) if width >= 7 else number + count[: width - len(number)]
        lines = [Text(set_cell_size(head, width), plain + Style(bold=inside or day == self.day))]
        # Tall cells keep an empty line at the end, which reads as a gap between weeks.
        room = height - 1 - (height > 2)
        for index in range(height - 1):
            label = ""
            if width >= 9 and index < room and index < len(here):
                item = here[index]
                more = len(here) - index
                if index == room - 1 and more > 1:
                    label = f" +{more} more"
                else:
                    label = f" {item.title}" if item.all_day or width < 15 else f" {words.clock(item, day)} {item.title}"
            if index == height - 2 and height > 2:
                lines.append(Text(" " * width))
            else:
                lines.append(Text(set_cell_size(label, width), plain))
        return lines

    def on_click(self, event: ui.Click) -> None:
        width, height = self._sizes()
        offset = event.get_content_offset(self)
        if offset is None:
            return
        row, column = (offset.y - 1) // height, offset.x // width
        weeks = self.weeks()
        if offset.y >= 1 and row < len(weeks) and column < 7:
            self.post_message(self.Picked(weeks[row][column]))


class Ribbon(Static):
    """A day from midnight to midnight as one line, with the busy parts filled in."""

    def show(self, items: list[Occurrence], day: date) -> None:
        self.data = items, day
        self.update(self._line())

    def on_resize(self) -> None:
        if hasattr(self, "data"):
            self.update(self._line())

    def _line(self) -> Text:
        items, day = self.data
        width = max(24, self.size.width)
        spans, now = busy_spans(items, day), events.now()
        colors = self.app.theme_variables
        text = Text(no_wrap=True, overflow="crop")
        for column in range(width):
            first, last = column * 1440 / width, (column + 1) * 1440 / width
            if day == now.date() and first <= now.hour * 60 + now.minute < last:
                text.append("┃", f"bold {Color.parse(colors['accent']).hex6}")
            elif any(a < last and b > first for a, b in spans):
                text.append("█", Color.parse(colors["primary"]).hex6)
            else:
                text.append("─", "dim")
        labels = [" "] * (width + 2)
        for hour in (0, 6, 12, 18):
            place = hour * width // 24
            labels[place:place + len(str(hour))] = str(hour)
        return text.append("\n" + "".join(labels).rstrip(), "dim")


def agenda_row(item: Occurrence, day: date) -> Table:
    row = Table.grid(expand=True, padding=(0, 1, 0, 0))
    row.add_column(width=11, no_wrap=True)
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    title = Text().append(words.titled(item.title), "bold")
    if item.tentative:
        title.append(" (maybe)", "italic")
    if item.repeats:
        title.append(" ↻", "dim")
    time = words.clock(item, day)
    if not item.all_day and item.first_day == day == item.last_day and item.end > item.start:
        time += f"–{item.end:%H:%M}"
    row.add_row(Text(time), title)
    if about := " · ".join(filter(None, (item.location, item.feed))):
        row.add_row("", Text(about, "dim"))
    return row


class CalendarScreen(Screen):
    BINDINGS = [
        ("escape", "back", "Back"),
        ("n", "new", "New event"),
        ("enter", "open", "Open"),
        ("e", "edit", "Edit"),
        ("d", "delete", "Delete"),
        ("t", "today", "Today"),
        ("g", "go_to", "Go to date"),
        ("f", "free", "Find free time"),
        ("s", "feeds", "Subscriptions"),
        Binding("left,h", "days(-1)", "Day before", show=False),
        Binding("right,l", "days(1)", "Day after", show=False),
        Binding("up,k", "step(-1)", "Week before", show=False),
        Binding("down,j", "step(1)", "Week after", show=False),
        Binding("pageup,left_square_bracket", "months(-1)", "Month before", show=False),
        Binding("pagedown,right_square_bracket", "months(1)", "Month after", show=False),
        Binding("tab", "switch", "Month or agenda", show=False),
        Binding("r,ctrl+r,f5", "refresh_feeds", "Refresh", show=False),
        Binding("question_mark", "toggle_keys", "All keys", show=False),
    ]

    def __init__(self, day: date | None = None) -> None:
        super().__init__()
        self.day = day or events.now().date()
        self.items: list[Occurrence] = []
        self.loaded: tuple[date, date] | None = None
        self.rows: list[tuple[date, Occurrence] | None] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="calendar"):
            yield MonthGrid(id="month")
            with Vertical(id="agenda-panel"):
                yield Static(id="day-head", markup=False)
                yield Ribbon(id="ribbon", markup=False)
                yield OptionList(id="agenda")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "Calendar"
        self.watcher = self.app.calendar_watch
        self.book = self.watcher.book
        self.grid = self.query_one(MonthGrid)
        self.agenda = self.query_one("#agenda", OptionList)
        self.grid.focus()
        self._draw()
        self.reload()
        self.set_interval(60, self.reload)  # moves the clock, and shows refreshed subscriptions
        # The new colors are only known after the app has restyled itself.
        self.watch(self.app, "theme", lambda: self.call_after_refresh(self._draw), init=False)

    # --- showing ---

    def reload(self) -> None:
        self.loaded = None
        self._fetch()

    @work(exclusive=True, group="calendar")
    async def _fetch(self) -> None:
        weeks = self.grid.weeks()
        start = min(weeks[0][0], self.day)
        end = max(weeks[-1][-1], self.day + AGENDA_DAYS * DAY) + DAY
        try:
            self.items = await in_thread(self.book.between, start, end)
        except Exception as error:
            self._error(error)
            return
        self.loaded = start, end
        self._draw()

    def _error(self, error: Exception) -> None:
        self.notify(str(error) or type(error).__name__, severity="error", timeout=8, markup=False)

    def _draw(self) -> None:
        now = events.now()
        today, day = now.date(), self.day
        self.grid.show(day, self.items, self.app.cfg["calendar"]["week_starts_monday"])
        self.grid.border_title = f"{day:%B %Y}"
        scale = Text("free ")
        for shade, _ in shades(self.app):
            scale.append("■ ", shade.hex6)
        self.grid.border_subtitle = (scale + Text("busy")).markup

        here = [o for o in self.items if o.on(day)]
        head = Text().append(words.long_day(day, today), "bold")
        head.append(f" · {words.day_distance(day, today)}", "dim")
        minutes = busy_minutes(here, day)
        if here:
            count = f"{len(here)} event{'' if len(here) == 1 else 's'}"
            head.append(f"\n{count}, {words.span(minutes)} busy" if minutes else f"\n{count}", "dim")
        else:
            head.append("\nNothing planned", "dim")
        self.query_one("#day-head", Static).update(head)
        self.query_one(Ribbon).show(here, day)
        self._draw_agenda(today)

    def _draw_agenda(self, today: date) -> None:
        kept = self._highlighted()
        options, self.rows = [], []
        for ahead in range(AGENDA_DAYS):
            day = self.day + ahead * DAY
            here = [o for o in self.items if o.on(day) and (not ahead or o.first_day == day)]
            if ahead and here:
                name = words.day_distance(day, today) if abs((day - today).days) < 2 else ""
                options.append(Option(
                    Text(f"{words.short_day(day, today)}{f' · {name}' if name else ''}", "italic"),
                    disabled=True,
                ))
                self.rows.append(None)
            for item in here:
                options.append(Option(agenda_row(item, day)))
                self.rows.append((day, item))
        if not options:
            options = [Option(Text("Free for the next two weeks. n adds an event.", "dim"), disabled=True)]
            self.rows = [None]
        self.agenda.clear_options()
        self.agenda.add_options(options)
        places = [i for i, row in enumerate(self.rows) if row]
        same = [i for i in places if kept and self._key(self.rows[i][1]) == self._key(kept)]
        if places:
            first = places[0]
            # Keep the place in the list, unless the chosen day has moved on.
            keep = same and (self.focused is self.agenda or self.rows[same[0]][0] == self.day)
            self.agenda.highlighted = same[0] if keep else first

    @staticmethod
    def _key(item: Occurrence) -> tuple:
        return item.uid, item.feed, item.original

    def _highlighted(self) -> Occurrence | None:
        index = self.agenda.highlighted
        row = self.rows[index] if index is not None and index < len(self.rows) else None
        return row[1] if row else None

    # --- moving ---

    def go(self, day: date) -> None:
        if not 1900 <= day.year <= 9000:
            return
        self.day = day
        self.grid.day = day
        weeks = self.grid.weeks()
        self._draw()
        if not self.loaded or weeks[0][0] < self.loaded[0] or max(
            weeks[-1][-1], day + (AGENDA_DAYS - 1) * DAY
        ) >= self.loaded[1]:
            self._fetch()

    @on(MonthGrid.Picked)
    def _picked(self, event: MonthGrid.Picked) -> None:
        self.go(event.day)

    def action_days(self, count: int) -> None:
        self.go(self.day + count * DAY)

    def action_step(self, count: int) -> None:
        if self.focused is not self.agenda:
            self.go(self.day + timedelta(weeks=count))
        elif count > 0:
            self.agenda.action_cursor_down()
        else:
            self.agenda.action_cursor_up()

    def action_months(self, count: int) -> None:
        self.go(self.day + relativedelta(months=count))

    def action_today(self) -> None:
        self.go(events.now().date())

    def action_switch(self) -> None:
        (self.grid if self.focused is self.agenda else self.agenda).focus()

    def action_back(self) -> None:
        if self.focused is self.agenda:
            self.grid.focus()
        else:
            self.dismiss()

    def action_toggle_keys(self) -> None:
        if self.query("HelpPanel"):
            self.app.action_hide_help_panel()
        else:
            self.app.action_show_help_panel()

    @work(exclusive=True, group="dialog")
    async def action_go_to(self) -> None:
        if day := await self.app.push_screen_wait(GoTo()):
            self.go(day)

    # --- events ---

    @on(OptionList.OptionSelected, "#agenda")
    def _selected(self) -> None:
        self._open_card()

    def action_open(self) -> None:
        if any(o.on(self.day) for o in self.items):
            self.agenda.focus()
        else:
            self.action_new()

    @work(exclusive=True, group="dialog")
    async def _open_card(self) -> None:
        item = self._highlighted()
        if item is None:
            return
        rule = ""
        if item.repeats and not item.feed:
            try:
                event = await in_thread(self.book.find, item.uid)
            except Exception as error:
                self._error(error)
                return
            rule = event.rrule if event else ""
        choice = await self.app.push_screen_wait(EventCard(item, rule))
        if choice == "edit":
            await self._edit(item)
        elif choice == "delete":
            await self._delete(item)

    @work(exclusive=True, group="dialog")
    async def action_new(self) -> None:
        await self._add()

    async def _add(self, text: str = "") -> None:
        event = await self.app.push_screen_wait(QuickAdd(self.day, text))
        if event:
            self._changed(events.localize(event.start))

    def _changed(self, start: date | None = None) -> None:
        self.loaded = None
        if start is not None:
            self.go(start if events.all_day(start) else start.date())
        else:
            self._fetch()
        self.watcher.tick()

    def _own(self, item: Occurrence | None) -> bool:
        if item is None:
            self.notify("Choose an event first")
        elif item.feed:
            self.notify(f"{item.feed} is a subscription, so it can only be changed where it comes from.", markup=False)
        else:
            return True
        return False

    @work(exclusive=True, group="dialog")
    async def action_edit(self) -> None:
        await self._edit(self._highlighted())

    async def _edit(self, item: Occurrence | None) -> None:
        if not self._own(item):
            return
        original = None
        try:
            event = await in_thread(self.book.find, item.uid)
        except Exception as error:
            self._error(error)
            return
        if event is None:
            self.reload()
            return
        if event.rrule:
            choice = await self.app.push_screen_wait(
                Pick(f"“{item.title}” repeats. Change:", ["Only this one", "All of them"])
            )
            if choice is None:
                return
            if choice == 0:
                original = item.original
                event = events.Event(
                    item.title, item.start, item.end, item.location, item.notes, "", item.remind, item.uid
                )
        saved = await self.app.push_screen_wait(EventForm(event, original=original, existing=True))
        if saved:
            self._changed(events.localize(saved.start) if original or not event.rrule else None)

    @work(exclusive=True, group="dialog")
    async def action_delete(self) -> None:
        await self._delete(self._highlighted())

    async def _delete(self, item: Occurrence | None) -> None:
        if not self._own(item):
            return
        which = ALL
        if item.repeats:
            choice = await self.app.push_screen_wait(Pick(
                f"“{item.title}” repeats. Delete:", ["Only this one", "This and all later ones", "All of them"]
            ))
            if choice is None:
                return
            which = (ONE, FOLLOWING, ALL)[choice]
        what = {
            ONE: f"“{item.title}” on {words.short_day(item.first_day, events.now().date())}",
            FOLLOWING: f"“{item.title}” from {words.short_day(item.first_day, events.now().date())} on",
            ALL: f"every “{item.title}”" if item.repeats else f"“{item.title}”",
        }[which]
        if not await self.app.push_screen_wait(Confirm(f"Delete {what}?", "Delete")):
            return
        try:
            await in_thread(self.book.delete, item.uid, which, item.original)
        except Exception as error:
            self._error(error)
            return
        self.notify("Deleted", timeout=2)
        self._changed()

    @work(exclusive=True, group="dialog")
    async def action_free(self) -> None:
        now = events.now()
        try:
            items = await in_thread(self.book.between, now.date(), now.date() + 7 * DAY)
        except Exception as error:
            self._error(error)
            return
        slots = free_slots(items, now)
        if not slots:
            self.notify("No free hour between 9 and 18 on the coming working days")
            return
        rows = [
            f"{words.short_day(day, now.date()):<16}{a // 60:02}:{a % 60:02}–{b // 60:02}:{b % 60:02}  {words.span(b - a)}"
            for day, a, b in slots
        ]
        index = await self.app.push_screen_wait(Pick("You're free. Choose a time to plan something", rows))
        if index is not None:
            day, start, _ = slots[index]
            await self._add(f" {day} {start // 60:02}:{start % 60:02}")

    @work(exclusive=True, group="dialog")
    async def action_feeds(self) -> None:
        await self.app.push_screen_wait(FeedsScreen())
        self.reload()

    @work(exclusive=True, group="refresh")
    async def action_refresh_feeds(self) -> None:
        self.notify("Refreshing…", timeout=2)
        await self.watcher.refresh()
        for problem in self.watcher.problems.values():
            self.notify(problem, severity="warning", markup=False)
        self.reload()
