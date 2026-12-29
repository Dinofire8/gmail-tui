"""Small charts drawn with text, in shades of the theme's main color."""

from collections import Counter
from datetime import date, timedelta

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.color import Color
from textual.widget import Widget

from gmail_tui.insights import busy_count, heat_level

BLOCKS = " ▁▂▃▄▅▆▇█"
EIGHTHS = " ▏▎▍▌▋▊▉"
WEEKS = 53


def shades(app) -> list[str]:
    """Five steps from "nothing" to the main color, whatever the theme."""
    variables = app.theme_variables
    base = Color.parse(variables["background"])
    text = Color.parse(variables["foreground"])
    main = Color.parse(variables["primary"])
    return [base.blend(text, 0.14).hex6] + [
        base.blend(main, share).hex6 for share in (0.45, 0.62, 0.8, 1)
    ]


def bar(value: float, top: float, width: int) -> str:
    """A horizontal bar, precise to an eighth of a character."""
    eighths = round(8 * width * value / top) if top else 0
    if value and not eighths:
        eighths = 1
    return ("█" * (eighths // 8) + EIGHTHS[eighths % 8].strip()).ljust(width)


def columns(counts: list[int], color: str, height: int = 5) -> Text:
    """Vertical bars, two characters apart."""
    top = max(counts, default=0) or 1
    text = Text(no_wrap=True)
    for row in range(height - 1, -1, -1):
        for count in counts:
            level = round(8 * height * count / top)
            if count:
                level = max(level, 1)
            text.append(BLOCKS[max(0, min(8, level - 8 * row))] + " ", color)
        text.append("\n")
    return text


def hours_chart(counts: list[int], color: str) -> Text:
    text = columns(counts, color)
    text.append("".join(f"{hour:02}".ljust(12) for hour in (0, 6, 12, 18)), "dim")
    return text


def bars(rows: list[tuple[str, int, str]], color: str, width: int = 24) -> Table:
    """Labelled horizontal bars: (label, value, note)."""
    top = max((value for _, value, _ in rows), default=0)
    table = Table.grid(padding=(0, 1))
    table.add_column(max_width=30, no_wrap=True, overflow="ellipsis")
    table.add_column(width=width, no_wrap=True)
    table.add_column(justify="right", no_wrap=True)
    table.add_column(no_wrap=True, style="dim")
    for label, value, note in rows:
        table.add_row(Text(label), Text(bar(value, top, width), color), f"{value:,}", Text(note))
    return table


class Heatmap(Widget, can_focus=True):
    """A year of days, one column per week. Arrows or a click pick a day."""

    DEFAULT_CSS = "Heatmap { height: 11; width: 100%; }"
    BINDINGS = [
        Binding("left", "step(-7)", "Week back", show=False),
        Binding("right", "step(7)", "Week on", show=False),
        Binding("up", "step(-1)", "Day back", show=False),
        Binding("down", "step(1)", "Day on", show=False),
    ]

    def __init__(self, days: Counter[date], today: date, since: date | None,
                 details: dict[date, str], **kwargs) -> None:
        super().__init__(**kwargs)
        self.days = days
        self.today = today
        self.since = since  # days before this weren't read
        self.details = details
        self.picked: date | None = None
        self.first = today - timedelta(days=today.weekday() + 7 * (WEEKS - 1))

    @property
    def cell(self) -> int:
        return 2 if self.size.width >= 4 + 2 * WEEKS else 1

    def _unread_day(self, day: date) -> bool:
        return self.since is not None and day < self.since

    def describe(self, day: date) -> str:
        when = f"{day:%A}, {day:%B} {day.day}"
        if self._unread_day(day):
            return f"{when}: not read yet, press m to go further back"
        count = self.days[day]
        text = f"{when}: {count or 'no'} message{'' if count == 1 else 's'}"
        return text + (f", most from {self.details[day]}" if day in self.details else "")

    def render(self) -> Group:
        colors, busy = shades(self.app), busy_count(self.days)
        months = [" "] * (WEEKS * self.cell + 4)
        free = 0
        for week in range(WEEKS):
            monday = self.first + timedelta(days=7 * week)
            start = 4 + week * self.cell
            new = any((monday + timedelta(days=d)).day == 1 for d in range(7))
            if (new or not week) and start >= free and start + 3 <= len(months):
                label = f"{monday + timedelta(days=6):%b}"
                if not week and (monday + timedelta(days=21)).month != (monday + timedelta(days=6)).month:
                    continue  # the next month's label needs the room
                months[start:start + 3] = label
                free = start + 4
        text = Text("".join(months) + "\n", "dim", no_wrap=True)
        for weekday in range(7):
            text.append({0: "Mon ", 2: "Wed ", 4: "Fri "}.get(weekday, "    "), "dim")
            for week in range(WEEKS):
                day = self.first + timedelta(days=7 * week + weekday)
                if day > self.today:
                    break
                unread = self._unread_day(day)
                color = colors[0 if unread else heat_level(self.days[day], busy)]
                if day == self.picked:
                    text.append("◆", "bold")
                else:
                    text.append("·" if unread else "■", color)
                text.append(" " * (self.cell - 1))
            text.append("\n")
        legend = Text("\n    Less ", "dim", no_wrap=True)
        for color in colors:
            legend.append("■ ", color)
        legend.append("More", "dim")
        if self.since and self.since > self.first:
            legend.append("   · not read yet", "dim")
        hint = "Tab here and use the arrows, or click a day"
        detail = Text(no_wrap=True, overflow="ellipsis")
        detail.append(f"    {self.describe(self.picked)}" if self.picked else f"    {hint}",
                      "bold" if self.picked else "dim italic")
        return Group(text + legend, detail)

    def _day_under(self, event: events.MouseEvent) -> date | None:
        offset = event.get_content_offset(self)
        return self._day_at(offset.x, offset.y) if offset else None

    def _day_at(self, x: int, y: int) -> date | None:
        week, weekday = (x - 4) // self.cell, y - 1
        if not (0 <= week < WEEKS and 0 <= weekday < 7 and x >= 4):
            return None
        day = self.first + timedelta(days=7 * week + weekday)
        return day if day <= self.today else None

    def on_mouse_move(self, event: events.MouseMove) -> None:
        day = self._day_under(event)
        self.tooltip = Text(self.describe(day)) if day else None

    def on_click(self, event: events.Click) -> None:
        if day := self._day_under(event):
            self.picked = day
            self.refresh()

    def on_focus(self) -> None:
        self.picked = self.picked or self.today
        self.refresh()

    def action_step(self, days: int) -> None:
        day = (self.picked or self.today) + timedelta(days=days)
        self.picked = min(self.today, max(self.first, day))
        self.refresh()
