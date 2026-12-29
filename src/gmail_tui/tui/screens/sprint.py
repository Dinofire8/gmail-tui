"""Going through the inbox one card at a time."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Static

from gmail_tui import compose, triage
from gmail_tui.lanes import thread_lane
from gmail_tui.later import OWED
from gmail_tui.models import Email, Thread, display_name
from gmail_tui.tui.changes import Change
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.inbox import MailScreen, count, file_size
from gmail_tui.tui.screens.later import ConversationScreen, progress
from gmail_tui.tui.screens.when import WhenScreen
from gmail_tui.tui.tasks import in_thread
from gmail_tui.when import exact, presets

LENGTHS = [("No timer", 0), ("5 minutes", 5), ("10 minutes", 10), ("20 minutes", 20)]
AHEAD = 2  # cards to load before you get to them
UNDO_LEVELS = 20  # older archive and trash decisions are sent
DONE = {
    "archive": "Archived", "trash": "Trashed", "star": "Starred", "snooze": "Snoozed",
    "owe": "Reply later", "skip": "Skipped",
}


@dataclass
class Decision:
    kind: str
    subject: str
    undo: Callable[[], int]
    change: Change | None = None  # what the server still has to be told


def preview(emails: list[Email], omitted: int) -> Text:
    """The newest message without its quoted history."""
    email = emails[0]
    body, trimmed = triage.without_quote(email.body or "(no text in this message)")
    text = Text()
    for item in email.attachments:
        text.append(f"📎 {item.filename} ({file_size(item)})\n", "italic")
    if email.attachments:
        text.append("\n")
    text.append(body)
    earlier = len(emails) - 1 + omitted
    if earlier or trimmed:
        rest = f"{earlier} earlier message{'' if earlier == 1 else 's'}" if earlier else "the quoted text"
        text.append(f"\n\n··· o shows {rest}", "dim italic")
    return text


class SprintScreen(Screen[None]):
    TITLE = "Sprint"
    BINDINGS = [
        ("e", "file('archive')", "Archive"),
        ("d", "file('trash')", "Trash"),
        ("s", "star", "Star"),
        ("z", "snooze", "Snooze"),
        ("r", "owe", "Reply later"),
        ("space", "skip", "Skip"),
        ("o", "open", "Open"),
        ("u", "undo", "Undo"),
        ("escape", "stop", "Finish"),
        Binding("enter", "enter", "Open or finish", show=False),
        Binding("U", "undo", "Undo", show=False),
        Binding("a", "answer", "Answer the ones put aside", show=False),
        Binding("j,down", "scroll(3)", "Down", show=False),
        Binding("k,up", "scroll(-3)", "Up", show=False),
    ]

    def __init__(self, mail: MailScreen, threads: list[Thread], minutes: int = 0) -> None:
        super().__init__()
        self.mail, self.cards, self.limit = mail, threads, minutes * 60
        self.position = 0
        self.decisions: list[Decision] = []
        self.pages: dict[str, tuple[list[Email], int]] = {}
        self.wanted: set[str] = set()  # being loaded
        self.finished = False
        self.owed: list[Thread] = []
        self.spent, self.started = 0.0, time.monotonic()

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="sprint-progress")
        with Vertical(id="sprint-card"):
            yield Static(id="sprint-head", markup=False)
            with VerticalScroll(id="sprint-body"):
                yield Static(id="sprint-text", markup=False)
        yield Static(id="sprint-status", markup=False)
        with VerticalScroll(id="sprint-summary"):
            yield Static(id="summary-text", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self._show()
        self.set_interval(1, self._show_progress)

    def on_unmount(self) -> None:
        for decision in self.decisions:
            if decision.change:
                self.app.changes.release(decision.change)
        try:
            triage.record(self._tally().decided, date.today())
        except OSError as error:
            self.app.notify(f"Couldn't save your streak: {error}", severity="warning", markup=False)

    # --- showing ---

    @property
    def thread(self) -> Thread | None:
        return self.cards[self.position] if self.position < len(self.cards) else None

    def _seconds(self) -> float:
        return self.spent + (0 if self.finished else time.monotonic() - self.started)

    def _tally(self) -> triage.Tally:
        counts: dict[str, int] = {}
        for decision in self.decisions:
            counts[decision.kind] = counts.get(decision.kind, 0) + 1
        return triage.Tally(counts, self._seconds())

    def _show(self) -> None:
        self.set_class(self.finished, "finished")
        self._show_progress()
        if self.finished:
            self._show_summary()
            self.query_one("#sprint-summary").focus()
            return
        thread, latest = self.thread, self.thread.latest
        head = Table.grid(expand=True, padding=(0, 1, 0, 0))
        head.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        head.add_column(justify="right", no_wrap=True)
        lane = thread_lane(thread)
        tags = [t for t in (self.mail.account_tag(thread), "unread" if thread.unread else "", "★" if thread.starred else "", lane) if t]
        head.add_row(Text(display_name(latest.sender), "bold"), Text(exact(latest.date), "dim", justify="right"))
        head.add_row(Text(latest.subject or "(no subject)"), Text(" · ".join(tags), "dim", justify="right"))
        self.query_one("#sprint-head", Static).update(head)
        self.query_one("#sprint-body").scroll_home(animate=False)
        self.query_one("#sprint-body").focus()
        self._show_page()
        self._show_status()
        self._load_ahead()

    def _show_page(self) -> None:
        page = self.pages.get(self.thread.key)
        self.query_one("#sprint-text", Static).update(preview(*page) if page else "Loading…")

    def _show_status(self) -> None:
        status = Text(no_wrap=True, overflow="ellipsis")
        if self.decisions:
            last = self.decisions[-1]
            status.append(f"{DONE[last.kind]}: {last.subject}", "italic")
            status.append(" · u to undo\n", "dim")
        else:
            status.append(f"u takes back your last {UNDO_LEVELS} decisions\n", "dim")
        after = self.cards[self.position + 1:self.position + 2]
        if after:
            latest = after[0].latest
            status.append(f"Next: {display_name(latest.sender)}, {latest.subject or '(no subject)'}", "dim")
        else:
            status.append("This is the last one", "dim")
        self.query_one("#sprint-status", Static).update(status)

    def _show_progress(self) -> None:
        total, seconds = len(self.cards), self._seconds()
        row = Table.grid(expand=True, padding=(0, 1))
        row.add_column(no_wrap=True)
        row.add_column(ratio=1, justify="center", no_wrap=True)
        row.add_column(justify="right", no_wrap=True)
        place = f"{total} of {total}" if self.finished else f"{self.position + 1} of {total}"
        if self.limit and seconds >= self.limit:
            clock = Text("time's up" if self.finished else "time's up, last one", "bold")
        elif self.limit:
            clock = Text(f"{triage.duration(self.limit - seconds)} left")
        else:
            clock = Text(triage.duration(seconds))
        if self.finished:
            place = f"{len(self.decisions)} of {total}"
        width = max(10, min(self.size.width, 100) - 40)
        done = len(self.decisions) / total
        row.add_row(place, Text(progress(done, width), self.app.theme_variables["accent"]), clock)
        self.query_one("#sprint-progress", Static).update(row)

    def _show_summary(self) -> None:
        tally, today = self._tally(), date.today()
        days = triage.load_days()
        if tally.decided:
            days[today.isoformat()] = days.get(today.isoformat(), 0) + tally.decided
        left = len(self.mail.threads)
        accent = self.app.theme_variables["accent"]
        text = Text()
        if not tally.decided:
            text.append("Nothing decided\n", "bold")
        elif not left and not self.mail.has_more:
            text.append("Inbox zero\n", f"bold {accent}")
        else:
            text.append(f"{tally.cleared} cleared\n", f"bold {accent}")
        if tally.decided:
            text.append(
                f"{count(self.cards[:tally.decided])} in {triage.duration(tally.seconds)}, "
                f"{triage.duration(tally.pace)} each\n"
            )
        text.append(f"{left} still in the list\n\n", "dim")
        most = max(tally.counts.values(), default=1)
        for kind, label in DONE.items():
            if number := tally.counts.get(kind):
                text.append(f"{label:<13}")
                text.append("█" * max(1, round(number / most * 24)), accent)
                text.append(f" {number}\n")
        run = triage.streak(days, today)
        recent = [days.get((today - timedelta(days=n)).isoformat(), 0) for n in range(13, -1, -1)]
        text.append(f"\n{'Streak':<13}{run} day{'' if run == 1 else 's'} in a row\n")
        text.append(f"{'Two weeks':<13}")
        text.append(triage.sparkline(recent) + "\n", accent)
        text.append("\nEnter  back to the inbox\n", "dim")
        if self.decisions:
            text.append("u      undo the last one and carry on\n", "dim")
        if self.owed:
            text.append(f"a      answer {count(self.owed)} you put aside\n", "dim")
        self.query_one("#summary-text", Static).update(text)

    # --- loading ---

    def _load_ahead(self) -> None:
        near = {t.key for t in self.cards[max(0, self.position - 1):self.position + 1 + AHEAD]}
        # Attachments can be large, so only keep what's close.
        self.pages = {key: page for key, page in self.pages.items() if key in near}
        for thread in self.cards[self.position:self.position + 1 + AHEAD]:
            if thread.key not in self.pages and thread.key not in self.wanted:
                self.wanted.add(thread.key)
                self._load_page(thread)

    @work(group="pages")
    async def _load_page(self, thread: Thread) -> None:
        source = self.mail.source_of(thread)
        try:
            page = await in_thread(
                source.client.read_thread, source.folder, source.thread.uids, source.thread.key
            )
        except Exception as error:
            if self.thread is thread and not self.finished:
                self.query_one("#sprint-text", Static).update(
                    f"Couldn't load this message. You can still decide, or press o to retry.\n\n{error}"
                )
            return
        finally:
            self.wanted.discard(thread.key)
        self.pages[thread.key] = page
        if self.thread is thread and not self.finished:
            self._show_page()

    # --- deciding ---

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        deciding = action in ("file", "star", "snooze", "owe", "skip", "open")
        if self.finished and deciding or action == "answer" and not (self.finished and self.owed):
            return False
        return True

    def _decide(self, kind: str, undo: Callable[[], int], change: Change | None = None) -> None:
        self.decisions.append(Decision(kind, self.thread.latest.subject or "(no subject)", undo, change))
        for old in self.decisions[:-UNDO_LEVELS]:
            if old.change:
                self.app.changes.release(old.change)
        self.position += 1
        if self.thread is None or (self.limit and self._seconds() >= self.limit):
            self._finish()
        else:
            self._show()

    def _finish(self) -> None:
        self.spent, self.finished = self._seconds(), True
        self.refresh_bindings()
        self._show()

    def action_file(self, role: str) -> None:
        undo = self.mail.hold_moves([self.thread], role, None)
        self._decide(role, undo, self.app.changes.held[-1])

    def action_star(self) -> None:
        thread, mail = self.thread, self.mail
        if thread.starred:
            self._decide("star", lambda: 1)
            return
        before = {m.uid for m in thread.messages if m.starred}
        mail._show_flag([thread], "\\Flagged", True)
        source = mail.source_of(thread)
        change = self.app.changes.add(Change(
            source.client.set_flag,
            (source.folder, source.thread.uids, source.thread.key, "\\Flagged", True),
            mail._change_failed,
        ), None)

        def undo() -> int:
            if not self.app.changes.cancel(change):
                return 0
            for message in thread.messages:
                message.starred = message.uid in before
            mail._show_list()
            return 1

        self._decide("star", undo, change)

    @work(exclusive=True, group="snooze")
    async def action_snooze(self) -> None:
        thread = self.thread
        when = await self.app.push_screen_wait(
            WhenScreen(f"Snooze “{thread.latest.subject}” until", presets())
        )
        if when and self.thread is thread:
            self._decide("snooze", self.mail.snooze_threads([thread], when))

    def action_owe(self) -> None:
        later, thread = self.app.later, self.thread
        item = self.mail._make_item(OWED, thread)
        before = later.find(item.account, OWED, item.key)
        later.put(item)
        self.owed.append(thread)
        self.mail._show_list()

        def undo() -> int:
            later.put(before) if before else later.drop(item)
            self.owed.remove(thread)
            self.mail._show_list()
            return 1

        self._decide("owe", undo)

    def action_skip(self) -> None:
        self._decide("skip", lambda: 1)

    def action_undo(self) -> None:
        if not self.decisions:
            self.notify("Nothing to undo")
            return
        if not self.decisions[-1].undo():
            self.notify("Too late to undo: that one has been sent", severity="warning")
            return
        self.decisions.pop()
        self.position -= 1
        if self.finished:
            self.finished, self.started = False, time.monotonic()
            self.refresh_bindings()
        self._show()

    # --- leaving ---

    def action_open(self) -> None:
        page = self.pages.get(self.thread.key)
        if page:
            self.app.push_screen(ConversationScreen(self.mail.source_of(self.thread).client, loaded=page))
        else:
            self._load_ahead()

    def action_enter(self) -> None:
        self.dismiss() if self.finished else self.action_open()

    def action_stop(self) -> None:
        if self.finished or not self.decisions:
            self.dismiss()
        else:
            self._finish()

    def action_scroll(self, lines: int) -> None:
        area = "#sprint-summary" if self.finished else "#sprint-body"
        self.query_one(area).scroll_relative(y=lines, animate=False)

    @work(exclusive=True, group="answer")
    async def action_answer(self) -> None:
        """Write the replies you put aside, one after another."""
        for source in map(self.mail.source_of, self.owed):
            try:
                emails, _ = await in_thread(
                    source.client.read_thread, source.folder, source.thread.uids, source.thread.key
                )
            except Exception as error:
                self.notify(str(error), severity="error", markup=False)
                return
            await self.app.push_screen_wait(
                ComposeScreen(compose.reply(emails[0], source.email), account=source.client.account)
            )
