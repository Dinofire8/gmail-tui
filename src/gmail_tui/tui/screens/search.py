from functools import partial

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import search, unified
from gmail_tui.client import Folder
from gmail_tui.models import Thread
from gmail_tui.store import MARK, UNMARK, Hit
from gmail_tui.tui.rows import FixedRow
from gmail_tui.tui.screens.inbox import MailScreen, short_date
from gmail_tui.tui.switching import badges_for, chip
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unified import AllInboxes

EXAMPLES = [
    ("from:sam invoice", "from Sam, mentioning an invoice"),
    ("has:attachment after:last month", "recent files"),
    ("is:unread before:monday", "what you haven't got to yet"),
    ('subject:"team lunch" on:yesterday', "an exact subject, one day"),
]
SERVER = object()  # the row that searches the server
LIMIT = 100


def marked(text: str, highlight: str, style: str = "") -> Text:
    """Text with its matches styled. Marks may be cut off, so they don't have to pair up."""
    result = Text(no_wrap=True, overflow="ellipsis")
    on = False
    for piece in text.replace(MARK, "\0" + MARK).replace(UNMARK, "\0" + UNMARK).split("\0"):
        if piece[:1] in (MARK, UNMARK):
            on = piece[0] == MARK
            piece = piece[1:]
        result.append(piece, highlight if on else style)
    return result


def hit_row(hit: Hit) -> Table:
    highlight = "bold underline"
    message = hit.summary
    weight = "bold" if message.unread else ""
    name, _, address = hit.sender.partition(" <")
    who = hit.sender if MARK in address and MARK not in name else name.strip('"')
    detail = hit.snippet
    if MARK not in detail and MARK in hit.recipient:
        detail = f"To: {hit.recipient}"
    if hit.from_server:
        detail = "Found on the server"
    place = f"{'📎 ' if hit.attachment else ''}{hit.label} · {short_date(message.date)}"
    row = Table.grid(expand=True, padding=(0, 1, 0, 0))
    row.add_column(width=1)
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    row.add_column(justify="right", no_wrap=True)
    row.add_row("●" if message.unread else "", marked(who, highlight, weight), Text(place, "dim"))
    row.add_row(
        "★" if message.starred else "", marked(hit.subject or "(no subject)", highlight, weight), ""
    )
    row.add_row("", marked(detail or "The text isn't saved yet", highlight, "dim"), "")
    return row


class SearchScreen(Screen):
    """Searches saved mail while typing. The search box keeps the focus."""

    CSS = """
    #find-box { height: 1fr; border: round $accent; }
    #find { margin: 0 0 1 0; }
    #find-status { height: auto; padding: 0 1; color: $text-muted; }
    #find-results { height: 1fr; border: none; padding: 0; background: transparent; }
    #find-results > .option-list--option { padding: 0 1; }
    #find-results > .option-list--option-highlighted,
    #find-results:focus > .option-list--option-highlighted {
        background: $secondary; color: $foreground; text-style: none;
    }
    """
    BINDINGS = [
        ("escape", "dismiss", "Back"),
        Binding("enter", "choose", "Open", show=False),
        ("ctrl+g", "server", "Search the server"),
        Binding("ctrl+s", "save", "Save search", priority=True),
        Binding("delete", "drop", "Forget search", priority=True),
        Binding("down", "step('cursor_down')", "Down", show=False),
        Binding("up", "step('cursor_up')", "Up", show=False),
        Binding("pagedown", "step('page_down')", "Page down", show=False),
        Binding("pageup", "step('page_up')", "Page up", show=False),
    ]

    def __init__(self, client=None) -> None:
        """Searches the active account, unless given another client."""
        super().__init__()
        self.client = client or self.app.client
        self.entries: list = []  # what each row stands for: a Hit, a search, SERVER or None
        self.found: list[Hit] = []  # on the server, for the text now in the box
        self.note = ""

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="find-box"):
            yield Input(placeholder="Search saved mail", id="find")
            yield Static(id="find-status", markup=False)
            yield OptionList(id="find-results")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.email = self.app.account.email  # whose list of searches is used
        self.everywhere = isinstance(self.client, AllInboxes)
        self.badges = badges_for([c.account for c in unified.members(self.client)])
        self.title = "Search"
        self.sub_title = "All accounts" if self.everywhere else self.client.account.email
        self.results = self.query_one("#find-results", OptionList)
        self.query_one("#find").focus()

    def on_screen_resume(self) -> None:
        self._look_up()  # a message may have been moved or read meanwhile

    @property
    def text(self) -> str:
        return self.query_one("#find", Input).value.strip()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # Elsewhere, delete belongs to the search box.
        return action != "drop" or not self.text

    @on(Input.Changed, "#find")
    def _typed(self) -> None:
        self.found, self.note = [], ""
        self.workers.cancel_group(self, "server")
        self.refresh_bindings()
        self._look_up()

    @work(exclusive=True, group="look-up")
    async def _look_up(self) -> None:
        text = self.text
        query = search.parse(text)
        hits, saved, texts = await in_thread(self.client.search_saved, query)
        if query.empty:
            self._show_searches(saved, texts)
            if query.problems:
                self._status(*query.problems)
            return
        known = {h.key for h in hits}
        extra = [h for h in self.found if h.key not in known]
        count = f"{LIMIT}+ matches, newest first" if len(hits) >= LIMIT else (
            f"{len(hits)} match{'' if len(hits) == 1 else 'es'} in saved mail"
        )
        notes = [count]
        if self.found or self.note:
            notes.append(self.note or f"{len(extra)} more on the server")
        if query.attachment and not self.found:
            notes.append("only messages saved with their text are known to have attachments")
        if text in search.load_searches(self.email)[0]:
            notes.append("★ saved search")
        self._status(*notes, *query.problems)

        both = sorted([*hits, *extra], key=lambda h: h.summary.date, reverse=True)
        rows = [(hit, FixedRow(self.results, 3, partial(self._row, hit))) for hit in both]
        if not (self.found or self.note):
            rows.append((SERVER, Text("Search the server too  (Ctrl+G)", "italic")))
        self._show(rows)

    def _row(self, hit: Hit) -> Table:
        if not self.everywhere:
            return hit_row(hit)
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=3)
        row.add_column(ratio=1)
        row.add_row(chip(self.badges[self.client.member_of(hit.summary).account.email]), hit_row(hit))
        return row

    def _status(self, *notes: str) -> None:
        self.query_one("#find-status", Static).update(" · ".join(n for n in notes if n))

    def _show_searches(self, saved: int, texts: int) -> None:
        if self.client.store.closed:
            self._status("Saving mail is turned off in Settings, so only the server can be searched")
        else:
            self._status(f"{saved:,} messages saved on this computer, {texts:,} with their text")
        kept, recent = search.load_searches(self.email)
        rows: list[tuple] = []
        for heading, mark, items in (("Saved searches", "★", kept), ("Recent", " ", recent)):
            if items:
                rows.append((None, Text(heading, "bold")))
                rows += [(item, Text(f"{mark} {item}")) for item in items]
        rows.append((None, Text("Try", "bold")))
        for example, meaning in EXAMPLES:
            row = Text(f"  {example}  ")
            row.append(meaning, "dim")
            rows.append((example, row))
        self._show(rows)

    def _show(self, rows: list[tuple]) -> None:
        old = self._current()
        self.entries = [entry for entry, _ in rows]
        self.results.clear_options()
        self.results.add_options([Option(row, disabled=entry is None) for entry, row in rows])
        # Keep the same message selected when coming back from it.
        keys = [entry.key if isinstance(entry, Hit) else None for entry in self.entries]
        index = keys.index(old.key) if isinstance(old, Hit) and old.key in keys else next(
            (i for i, entry in enumerate(self.entries) if entry is not None), None
        )
        self.results.highlighted = index

    def _current(self):
        index = self.results.highlighted
        return self.entries[index] if index is not None and index < len(self.entries) else None

    # --- keys ---

    def action_step(self, action: str) -> None:
        getattr(self.results, f"action_{action}")()

    @on(Input.Submitted, "#find")
    @on(OptionList.OptionSelected, "#find-results")
    def action_choose(self) -> None:
        entry = self._current()
        if entry is SERVER:
            self.action_server()
        elif isinstance(entry, Hit):
            search.remember(self.email, self.text)
            self._open_hit(entry)
        elif entry:
            box = self.query_one("#find", Input)
            box.value = entry
            box.cursor_position = len(entry)
            box.focus()

    @work(exclusive=True, group="open")
    async def _open_hit(self, hit: Hit) -> None:
        client, hit = unified.own_hit(self.client, hit)
        thread = await in_thread(client.saved_conversation, hit)
        self.app.push_screen(ResultScreen(hit, thread, client))

    @work(exclusive=True, group="server")
    async def action_server(self) -> None:
        text = self.text
        query = search.parse(text)
        if query.empty:
            self.notify("Type something to search for first")
            return
        where = "every account" if self.everywhere else self.client.account.provider.name
        self._status(f"Searching {where}…")
        search.remember(self.email, text)
        try:
            self.found, ignored = await in_thread(self.client.search_server, query)
        except Exception as error:
            self._look_up()
            self.notify(str(error) or type(error).__name__, severity="error", timeout=8, markup=False)
            return
        if self.everywhere and self.client.unsearched:
            self.notify(
                f"Couldn't search {', '.join(self.client.unsearched)}", severity="warning", markup=False
            )
        if ignored:
            self.note = f"{len(self.found)} on the server, which can't filter by {ignored}"
        elif not self.found:
            self.note = "nothing on the server"
        self._look_up()

    def action_save(self) -> None:
        if not self.text:
            self.notify("Type a search to save it")
            return
        saved = search.toggle_saved(self.email, self.text)
        self.notify("Search saved" if saved else "No longer saved", timeout=2)
        self._look_up()

    def action_drop(self) -> None:
        entry = self._current()
        if isinstance(entry, str):
            search.drop(self.email, entry)
            self._look_up()


class ResultScreen(MailScreen):
    """The folder a result is in, with the result open. Back returns to the search."""

    def __init__(self, hit: Hit, thread: Thread, client=None) -> None:
        super().__init__(hit.role, client, Folder(hit.folder, hit.label, hit.role))
        self.result = thread

    def on_mount(self) -> None:  # Textual also calls MailScreen.on_mount
        self.call_after_refresh(self._open, self.result)

    def _show_list(self, focus: str | None = None) -> None:
        first = self._highlighted() is None  # select the row of the open message
        super()._show_list(focus or (self.result.key if first else None))

    def action_back(self) -> None:
        if self.focused is self.reader:
            self.app.pop_screen()
        else:
            super().action_back()

    def action_search_saved(self) -> None:
        self.app.pop_screen()
