import time
from dataclasses import replace
from datetime import datetime

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import compose, unified
from gmail_tui.later import (
    BACK, DUE, OWED, REPLIED, SNOOZE, WAITING, Item, look_up, settle,
)
from gmail_tui.models import Email
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.inbox import render_thread
from gmail_tui.tui.screens.when import WhenScreen
from gmail_tui.tui.switching import badges_for, chip
from gmail_tui.tui.tasks import in_thread
from gmail_tui.when import away, exact, presets


def progress(done: float, width: int = 10) -> str:
    filled = round(min(1, max(0, done)) * width)
    return "━" * filled + "╌" * (width - filled)


def item_row(item: Item) -> Table:
    now, until = time.time(), datetime.fromtimestamp(item.until)
    if item.kind == OWED:
        status = f"put aside {away(datetime.fromtimestamp(item.since))}"
    elif item.state == REPLIED:
        status = "replied"
    elif item.kind == SNOOZE:
        status = "back in the inbox" if item.state == BACK else f"{exact(until)} · {away(until)}"
    elif item.state == DUE or item.until <= now:
        status = f"no reply · due {away(until)}"
    else:
        done = (now - item.since) / max(1, item.until - item.since)
        status = f"{progress(done)} until {exact(until)}"
    bold = "bold" if item.state in (DUE, REPLIED, BACK) else ""
    row = Table.grid(expand=True, padding=(0, 1, 0, 0))
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    row.add_column(justify="right", no_wrap=True)
    row.add_row(Text(item.who, bold), Text(status, bold))
    row.add_row(Text(item.subject, "dim"), "")
    return row


async def fetch(client, item: Item) -> tuple[list[Email], int]:
    found = await in_thread(look_up, client, item)
    if not found:
        raise RuntimeError("This conversation can't be found any more. It may have been moved.")
    folder, messages = found[0]
    return await in_thread(client.read_thread, folder, [m.uid for m in messages], item.key)


class ConversationScreen(Screen):
    """One conversation, to read or answer. Doesn't mark it as read."""

    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("r", "reply", "Reply"),
        ("a", "reply(True)", "Reply all"),
        ("f", "forward", "Forward"),
        Binding("j", "scroll(3)", "Down", show=False),
        Binding("k", "scroll(-3)", "Up", show=False),
    ]

    def __init__(self, client, item: Item | None = None, loaded: tuple | None = None) -> None:
        super().__init__()
        self.client, self.item, self.loaded = client, item, loaded
        self.emails: list[Email] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="conversation"):
            yield Static("Loading…", id="conversation-text", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = self.client.account.email
        self.query_one("#conversation").focus()
        self._fill()

    @work
    async def _fill(self) -> None:
        text = self.query_one("#conversation-text", Static)
        try:
            self.emails, omitted = self.loaded or await fetch(self.client, self.item)
        except Exception as error:
            text.update(f"Couldn't open this conversation.\n\n{error}")
            return
        text.update(render_thread(self.emails, omitted))

    def action_scroll(self, lines: int) -> None:
        self.query_one("#conversation").scroll_relative(y=lines, animate=False)

    def action_reply(self, everyone: bool = False) -> None:
        if self.emails:
            draft = compose.reply(self.emails[0], self.client.account.email, everyone)
            self.app.push_screen(ComposeScreen(draft, account=self.client.account))

    def action_forward(self) -> None:
        if self.emails:
            self.app.push_screen(
                ComposeScreen(compose.forward(self.emails[0]), account=self.client.account)
            )


class LaterScreen(Screen[None]):
    """A list of conversations to come back to."""

    BINDINGS = [
        ("escape", "dismiss", "Back"),
        ("x", "remove", "Remove"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]
    SECTIONS: list[tuple[str, str, str]] = []  # kind, heading, text if empty
    NOTE = ""

    def __init__(self, client) -> None:
        super().__init__()
        self.client = client
        self.badges = badges_for([c.account for c in unified.members(client)])
        self.rows: list[Item | None] = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(self.NOTE, id="later-note", markup=False)
        yield OptionList(id="later-list")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self._fill()
        self.query_one("#later-list").focus()
        self.set_interval(30, self._fill)

    def _items(self, kind: str) -> list[Item]:
        """From every account behind the client, the soonest first."""
        found = [
            i for c in unified.members(self.client) for i in self.app.later.all(c.account.email, kind)
        ]
        return sorted(found, key=lambda i: (i.until, i.since))

    def _row(self, item: Item) -> Table:
        if len(unified.members(self.client)) == 1:
            return item_row(item)
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=3)
        row.add_column(ratio=1)
        row.add_row(chip(self.badges[item.account]), item_row(item))
        return row

    def _client_of(self, item: Item):
        return unified.member(self.client, item.account)

    def _fill(self) -> None:
        options = self.query_one("#later-list", OptionList)
        index = options.highlighted or 0
        self.rows, shown = [], []
        for kind, heading, empty in self.SECTIONS:
            items = self._items(kind)
            self.rows += [None, *items] if items else [None, None]
            shown.append(Option(Text(f"{heading} · {len(items)}", "bold underline"), disabled=True))
            shown += [Option(self._row(i)) for i in items] or [Option(Text(empty, "dim"), disabled=True)]
        options.clear_options()
        options.add_options(shown)
        places = [i for i, item in enumerate(self.rows) if item]
        if places:
            options.highlighted = next((i for i in places if i >= index), places[-1])

    def _current(self) -> Item | None:
        index = self.query_one("#later-list", OptionList).highlighted
        return self.rows[index] if index is not None and index < len(self.rows) else None

    def action_step(self, step: int) -> None:
        options = self.query_one("#later-list", OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    @on(OptionList.OptionSelected)
    def _open_item(self) -> None:
        if item := self._current():
            self.app.push_screen(ConversationScreen(self._client_of(item), item))
            if item.state == REPLIED:  # you've seen the answer
                self.app.later.drop(item)
                self._fill()

    def action_remove(self) -> None:
        if item := self._current():
            self.app.later.drop(item)
            self._fill()

    @work(exclusive=True)
    async def action_change_time(self) -> None:
        item = self._current()
        if item is None or item.kind == OWED:
            return
        note = "" if item.kind == WAITING else "It's hidden in this app only."
        when = await self.app.push_screen_wait(WhenScreen("Change the time to", presets(), note))
        if when:
            self.app.later.put(replace(item, until=when.timestamp(), state=""))
            self._fill()


class SnoozedScreen(LaterScreen):
    TITLE = "Snoozed"
    BINDINGS = [("x", "remove", "Bring back now"), ("z", "change_time", "Change time")]
    SECTIONS = [(SNOOZE, "Snoozed", "Nothing is snoozed. Press z on a conversation to hide it for a while.")]
    NOTE = (
        "Snoozed mail is hidden in this app only, and never leaves your inbox on the server. "
        "A new message brings it back early."
    )


class WaitingScreen(LaterScreen):
    TITLE = "Waiting on"
    BINDINGS = [
        ("n", "nudge", "Write a nudge"),
        ("x", "remove", "Stop waiting"),
        ("w", "change_time", "Change time"),
    ]
    SECTIONS = [
        (WAITING, "They owe you a reply", "Nobody. Press w on a conversation to be reminded if no reply comes."),
        (OWED, "You owe them a reply", "Nobody. Press r in a sprint to put a conversation here."),
    ]
    NOTE = "Reminders are kept in this app only. An answer settles them automatically."

    def on_mount(self) -> None:
        self._check()

    @work(exclusive=True, group="check")
    async def _check(self) -> None:
        """Look for replies that came, or that you sent from somewhere else."""
        later = self.app.later
        items = [i for i in self._items(WAITING) if i.state != REPLIED] + self._items(OWED)
        failed = {}  # by account
        for number, item in enumerate(items, 1):
            self.sub_title = f"checking {number} of {len(items)}"
            if item.account in failed:
                continue
            try:
                found = await in_thread(look_up, self._client_of(item), item)
            except Exception as error:
                failed[item.account] = error
                self.notify(str(error), severity="error", markup=False)
                continue
            if item in later.items and settle(later, item, [m for _, ms in found for m in ms]):
                self._fill()
        self.sub_title = "couldn't check for replies" if failed else ""

    @work(exclusive=True)
    async def action_nudge(self) -> None:
        item = self._current()
        if item is None:
            return
        try:
            emails, _ = await fetch(self._client_of(item), item)
        except Exception as error:
            self.notify(str(error), severity="error", markup=False)
            return
        account = self._client_of(item).account
        draft = compose.reply(emails[0], account.email)
        if item.kind == WAITING and item.state != REPLIED:
            draft.body = f"\nHi,\n\nJust checking in on this. Is there any news?\n{draft.body}"
        self.app.push_screen(ComposeScreen(draft, account=account))
