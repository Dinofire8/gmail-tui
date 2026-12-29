import time
from collections import Counter, defaultdict
from datetime import datetime

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Static

from gmail_tui import insights, unsubscribe
from gmail_tui.insights import Scan, duration
from gmail_tui.tui.charts import Heatmap, bars, hours_chart, shades
from gmail_tui.tui.screens.scan import ScanDialog
from gmail_tui.tui.tasks import in_thread

INTRO = """\
See what your mailbox looks like: your busiest days and hours, who writes the most, how much of it is newsletters, and how fast you reply.

Press Enter to read the headers of your recent mail. Only senders, subjects and dates are read, and they stay on this computer."""


def tiles(scan: Scan, now: float) -> Table:
    received = scan.received
    yours = insights.median_reply(insights.reply_times(scan.records)[0])
    bulk = sum(r.bulk for r in received)
    total = len(received) or 1
    cells = [
        (f"{len(received) / insights.covered_days(scan, now):.1f}", "messages a day"),
        (f"{round(100 * bulk / total)}%", "newsletters and lists"),
        (f"{round(100 * sum(not r.unread for r in received) / total)}%", "marked as read"),
        (duration(yours) if yours is not None else "–", "typical reply time"),
        (f"{len(scan.records) - len(received):,}", "sent by you"),
    ]
    table = Table.grid(expand=True, padding=(0, 1))
    for _ in cells:
        table.add_column(ratio=1)
    table.add_row(*(Text(value, "bold") for value, _ in cells))
    table.add_row(*(Text(label, "dim") for _, label in cells))
    return table


class InsightsScreen(Screen):
    DEFAULT_CSS = """
    InsightsScreen #insights { padding: 0 1; }
    InsightsScreen .panel { height: auto; border: round $border 50%; padding: 0 1; }
    InsightsScreen .panel:focus { border: round $accent; }
    InsightsScreen Heatmap.panel { height: 13; }
    InsightsScreen #insight-times { height: auto; }
    InsightsScreen #insight-times .panel { width: 1fr; height: 9; }
    InsightsScreen.-narrow #insight-times { layout: vertical; }
    InsightsScreen.-narrow #insight-times .panel { width: 100%; height: auto; }
    """
    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("d", "declutter", "Declutter"),
        ("p", "people", "People"),
        ("m", "further", "Go further back"),
        ("ctrl+r,f5", "rescan", "Read again"),
        ("enter", "begin", "Start"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.scan: Scan | None = None
        self.ready = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield VerticalScroll(id="insights")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "Insights"
        self.query_one("#insights").focus()

    def on_screen_resume(self) -> None:
        self._load()  # Declutter may have changed it

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action == "begin":
            return self.ready and self.scan is None
        if action in ("declutter", "people", "further", "rescan"):
            return self.scan is not None
        return True

    @work(exclusive=True, group="load")
    async def _load(self) -> None:
        email = self.app.account.email
        self.scan = await in_thread(insights.load, email)
        history = await in_thread(unsubscribe.load_history, email)
        self.ready = True
        self.refresh_bindings()
        box = self.query_one("#insights", VerticalScroll)
        position = box.scroll_y
        async with self.batch():
            await box.remove_children()
            if self.scan is None:
                await box.mount(Static(INTRO, classes="panel", markup=False))
                return
            await box.mount(*self._panels(self.scan, history))
        box.scroll_to(y=position, animate=False)

    def _panels(self, scan: Scan, history: dict) -> list:
        now, received = time.time(), scan.received
        color = shades(self.app)[-1]
        senders = insights.by_sender(received)
        names = {s.address: s.label for s in senders}

        overview = Static(tiles(scan, now), classes="panel", id="insight-tiles")
        overview.border_title = "Overview"
        overview.border_subtitle = Text(
            f"{len(scan.records):,} messages, checked {insights.ago(scan.scanned, now)}"
        ).markup

        late = [names.get(a, a) for a in unsubscribe.late_mail(scan.records, history)]
        text = Text()
        for note in insights.observations(scan, late, now):
            text.append(("\n" if text else "") + "• " + note)
        notes = Static(text, classes="panel", id="insight-notes")
        notes.border_title = "What stands out"

        by_day = defaultdict(Counter)
        for record in received:
            by_day[datetime.fromtimestamp(record.when).date()][record.name or record.address] += 1
        details = {d: c.most_common(1)[0][0] for d, c in by_day.items() if c.most_common(1)[0][1] > 1}
        since = datetime.fromtimestamp(scan.since).date() if scan.since else None
        heatmap = Heatmap(
            insights.per_day(received), datetime.fromtimestamp(now).date(), since, details,
            classes="panel", id="heatmap",
        )
        heatmap.border_title = "Mail received each day"

        times = [datetime.fromtimestamp(r.when) for r in received]
        hour_counts, day_counts = Counter(t.hour for t in times), Counter(t.weekday() for t in times)
        hours = Static(
            hours_chart([hour_counts[h] for h in range(24)], color), classes="panel", id="hours"
        )
        busiest = max(range(24), key=lambda h: hour_counts[h])
        hours.border_title = f"By hour, busiest at {insights.hour_label(busiest)}"
        week = Static(bars(
            [(day[:3], day_counts[i], "") for i, day in enumerate(insights.WEEKDAYS)], color, 30,
        ), classes="panel", id="weekdays")
        week.border_title = "By weekday"

        top = Static(bars([
            (s.label, s.count, f"{round(100 * s.read_share):3}% read") for s in senders[:10]
        ], color, 30), classes="panel", id="top-senders")
        top.border_title = "Top senders"
        return [overview, notes, heatmap, Horizontal(hours, week, id="insight-times"), top]

    @work(exclusive=True, group="scan")
    async def _start_scan(self, limit: int) -> None:
        # Resuming this screen reloads what the dialog saved.
        await self.app.push_screen_wait(ScanDialog(limit))
        self.app.load_known_addresses()

    def action_begin(self) -> None:
        self._start_scan(insights.LIMITS[0])

    def action_rescan(self) -> None:
        self._start_scan(self.scan.limit)

    def action_further(self) -> None:
        limit = next((n for n in insights.LIMITS if n > self.scan.limit), None)
        if limit is None or not self.scan.since:
            self.notify("All of it has been read" if not self.scan.since
                        else "This is as far back as it goes")
            return
        self._start_scan(limit)

    def action_declutter(self) -> None:
        from gmail_tui.tui.screens.declutter import DeclutterScreen
        self.app.push_screen(DeclutterScreen())

    def action_people(self) -> None:
        from gmail_tui.tui.screens.people import PeopleScreen
        self.app.push_screen(PeopleScreen())
