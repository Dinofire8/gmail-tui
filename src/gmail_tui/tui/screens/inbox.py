import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import compose
from gmail_tui.client import Folder
from gmail_tui.insights import Record
from gmail_tui.config import save_config
from gmail_tui.lanes import LANES, thread_lane
from gmail_tui.later import lasting_key
from gmail_tui.models import (
    Attachment, Email, Summary, Thread, display_name, group_threads, parse_sender, split_addresses,
)
from gmail_tui.reader import file_size, render_thread  # noqa: F401
from gmail_tui.tui import changes
from gmail_tui.tui.changes import Change
from gmail_tui.tui.later_actions import LaterActions
from gmail_tui.tui.offline import OfflineBar, is_offline, saved_list
from gmail_tui.tui.rows import FixedRow
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.invite import CalendarActions
from gmail_tui.tui.screens.people import PeopleScreen, PersonCard
from gmail_tui.tui.screens.reader import FindInput, ReaderScreen
from gmail_tui.tui.screens.unsubscribe import unsubscribe_from
from gmail_tui.tui.tasks import in_thread


BIG_BATCH = 10  # ask before changing more conversations than this


def short_date(date: datetime) -> str:
    now = datetime.now()
    if date.date() == now.date():
        return f"{date:%H:%M}"
    return f"{date:%b} {date.day}" if date.year == now.year else f"{date:%Y-%m-%d}"


def thread_row(thread: Thread, outgoing: bool, marked: bool = False, note: str = "") -> Table:
    latest = thread.latest
    if outgoing:
        who = "To: " + ", ".join(n or a for n, a in split_addresses(latest.to))
    else:
        who = display_name(latest.sender) or "(no sender)"
    if len(thread.messages) > 1:
        who += f" ({len(thread.messages)})"
    style = "bold" if thread.unread else ""
    row = Table.grid(expand=True, padding=(0, 1, 0, 0))
    row.add_column(width=1)
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    row.add_column(justify="right", no_wrap=True)
    row.add_row("✓" if marked else "●" if thread.unread else "", Text(who, style), Text(short_date(latest.date), justify="right"))
    row.add_row(
        "★" if thread.starred else "", Text(latest.subject or "(no subject)", style or "dim"),
        Text(note, "italic", justify="right"),
    )
    return row


def count(threads: list[Thread]) -> str:
    return "1 conversation" if len(threads) == 1 else f"{len(threads)} conversations"


def save_attachment(item: Attachment, folder: Path) -> Path:
    """Save under a safe name, never replacing an existing file."""
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[/\\:*?"<>|]', "_", item.filename).lstrip(". ") or "attachment"
    stem, suffix = Path(name).stem[:150], Path(name).suffix[:20]
    for number in range(1000):
        path = folder / f"{stem}{f' ({number})' if number else ''}{suffix}"
        try:
            with open(path, "xb") as f:
                f.write(item.data)
            return path
        except FileExistsError:
            continue
    raise OSError(f"Too many files named {name}")


class MailScreen(CalendarActions, LaterActions, ReaderScreen):
    # The footer has what fits in 120 columns: more is cut off, and slow to redraw.
    # The rest is under "All keys".
    BINDINGS = [
        ("question_mark", "toggle_keys", "All keys"),
        ("escape", "back", "Back"),
        ("T", "sprint", "Sprint"),
        ("c", "compose", "Compose"),
        ("r", "reply", "Reply"),
        Binding("a", "reply_all", "Reply all", show=False),
        Binding("f", "forward", "Forward", show=False),
        ("e", "move('archive')", "Archive"),
        ("d", "move('trash')", "Trash"),
        ("z", "snooze", "Snooze"),
        Binding("u", "toggle_unread", "Read/unread", show=False),
        ("s", "toggle_star", "Star"),
        ("slash", "search", "Search"),
        Binding("ctrl+f", "search_saved", "Search saved mail", show=False, priority=True),
        ("g", "folders", "Folders"),
        Binding("space", "mark", "Mark", show=False),
        Binding("l", "links", "Links", show=False),
        Binding("v", "attachments", "Save files", show=False),
        Binding("p", "person", "Person", show=False),
        Binding("P", "people", "People", show=False),
        Binding("x", "unsubscribe", "Unsubscribe", show=False),
        Binding("m", "more", "Load more", show=False),
        Binding("i", "calendar", "Calendar", show=False),
        Binding("E", "make_event", "Make event", show=False),
        Binding("I", "invite", "Invitation", show=False),
        Binding("ctrl+r,f5", "refresh", "Refresh", show=False),
        Binding("D", "app.drafts", "Drafts", show=False),
        Binding("O", "app.outbox", "Outbox", show=False),
        Binding("Z", "snoozed", "Snoozed list", show=False),
        Binding("w", "remind", "Remind if no reply", show=False),
        Binding("W", "waiting", "Waiting on", show=False),
        Binding("U", "undo", "Undo", show=False),
        Binding("L", "lanes", "Lanes", show=False),
        Binding("A", "app.autopilot", "Autopilot", show=False),
        Binding("B", "app.edition", "Daily Edition", show=False),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]

    def __init__(self, role: str = "inbox") -> None:
        super().__init__()
        self.role = role
        self.folder: Folder | None = None
        self.messages: list[Summary] = []
        self.threads: list[Thread] = []
        self.query_text = ""
        self.has_more = False
        self.loading_list = False
        self.refresh_late = False
        self.loaded = False  # whether this list has come from the server yet
        self.opened: Thread | None = None
        self.emails: list[Email] = []
        self.moved: set[tuple[str, int]] = set()  # hidden even if a slow fetch returns them
        self.returned: list[Summary] = []  # back from snooze, but too old to be loaded
        self.rows: list[Thread | None] = []  # None for a lane's heading
        self.marked: set[str] = set()
        self.undos: list[Callable[[], int]] = []
        self.checking = False
        self.revisited: set[str] = set()

    def compose(self) -> ComposeResult:
        yield Header()
        yield OfflineBar()
        with Horizontal(id="panes"):
            with Vertical(id="list-panel"):
                yield Input(placeholder="Search, then Enter", id="search")
                yield OptionList(id="thread-list")
            with VerticalScroll(id="reader"):
                yield Static("Select a message", id="message", markup=False)
                yield FindInput()
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.client = self.app.client
        self.moved = self.app.changes.moving(self.client)
        self.title = self.app.account.email
        self.options = self.query_one("#thread-list", OptionList)
        self.reader = self.query_one("#reader", VerticalScroll)
        self.options.focus()
        self._load()
        seconds = self.app.cfg["inbox"]["refresh_seconds"]
        if seconds:
            self.set_interval(max(30, seconds), self._refresh_quietly)
        self.set_interval(30, self._look_after)
        self.set_interval(5, self._catch_up)

    # --- list ---

    def _refresh_quietly(self) -> None:
        # Without a folder the first load failed, and this is another try.
        if not (self.query_text or self.loading_list):
            self.refresh_late = bool(self.app.pending)
            if not self.app.pending:
                self._load(quiet=True)

    def _catch_up(self) -> None:
        """Refresh if it was put off, such as while mail rules ran."""
        if self.refresh_late:
            self._refresh_quietly()

    @work(exclusive=True, group="list")
    async def _load(self, more: bool = False, quiet: bool = False) -> None:
        page = self.app.cfg["inbox"]["max_results"]
        self.loading_list = True
        panel = self.query_one("#list-panel")
        if not quiet:
            panel.border_title = "Loading…"
        try:
            if self.folder is None:
                self.folder = await in_thread(self.client.folder, self.role)
                if self.folder is None:
                    raise RuntimeError(f"This account has no {self.role} folder")
            if not (more or self.messages or self.query_text):
                await self._show_saved(page)
            offset = len(self.messages) if more else 0
            limit = page if more else max(page, len(self.messages))
            found, self.has_more = await in_thread(
                self.client.list_messages, self.folder.name, limit, offset, self.query_text
            )
        except Exception as error:
            panel.border_title, panel.border_subtitle = "Couldn't load", ""
            if not quiet:
                self._error(error)
            return
        finally:
            self.loading_list = False
        found = [m for m in found if (self.folder.name, m.uid) not in self.moved]
        known = {m.uid for m in self.messages}
        if self.folder.role == "inbox" and not (more or self.query_text):
            self.app.mail_watch.look(self.client.account.email, found)
        if quiet and self.loaded and self.folder.role == "inbox":
            new = [m for m in found if m.unread and m.uid > max(known, default=0)]
            if new:
                self.notify(
                    display_name(new[-1].sender) if len(new) == 1 else f"{len(new)} messages",
                    title="New mail", markup=False,
                )
        self.messages = (
            self.messages + [m for m in found if m.uid not in known] if more else found
        )
        self.loaded = True
        for message in found:
            for _, addr in split_addresses(message.sender, message.to):
                self.app.known_addresses[addr] = None
        self._show_list()
        self._look_after()

    async def _show_saved(self, page: int) -> None:
        """Start with the list as it was last time, while the server is asked."""
        saved = await in_thread(saved_list, self.client, self.folder.name, page)
        if saved and saved[0]:
            self.messages = [m for m in saved[0] if (self.folder.name, m.uid) not in self.moved]
            self.has_more = saved[1]
            self._show_list()
            self.query_one("#list-panel").border_subtitle = "Checking for new mail…"

    def _outgoing(self) -> bool:
        return self.folder is not None and self.folder.role in ("sent", "drafts")

    def _show_list(self, focus: str | None = None) -> None:
        current = self._highlighted()
        focus = focus or (current.key if current else None)
        index = self.options.highlighted or 0
        known = {m.uid for m in self.messages}
        self.returned = [m for m in self.returned if m.uid not in known]
        threads = group_threads(self.messages + self.returned)
        back, threads = self._without_snoozed(threads)
        self.rows = [*back]
        if self._in_lanes():
            headings = {}
            for lane in LANES:
                if members := [t for t in threads if thread_lane(t) == lane]:
                    headings[len(self.rows)] = f"{lane} · {len(members)}"
                    self.rows += [None, *members]
        else:
            headings = {}
            self.rows += threads
        self.threads = [t for t in self.rows if t]
        self.marked &= {t.key for t in self.threads}
        self.notes = self._later_notes()
        self.options.clear_options()
        self.options.add_options(
            [
                Option(self._row(t)) if t else Option(Text(headings[i], "bold underline"), disabled=True)
                for i, t in enumerate(self.rows)
            ]
            or [Option(Text("Nothing here", "dim"), disabled=True)]
        )
        if self.threads:
            places = [i for i, t in enumerate(self.rows) if t]
            same = [i for i in places if self.rows[i].key == focus]
            self.options.highlighted = next(
                iter(same or [i for i in places if i >= index]), places[-1]
            )
        self._show_titles()

    def _row(self, thread: Thread) -> FixedRow:
        about = (thread, self._outgoing(), thread.key in self.marked, self.notes.get(thread.key, ""))
        return FixedRow(self.options, 2, lambda: thread_row(*about))

    def _show_titles(self) -> None:
        unread = sum(t.unread for t in self.threads)
        panel = self.query_one("#list-panel")
        name = f"“{self.query_text}” in {self.folder.label}" if self.query_text else self.folder.label
        parts = [name, f"{unread} unread" if unread else "", *self._later_counts()]
        panel.border_title = Text(" · ".join(p for p in parts if p)).markup
        if self.marked:
            panel.border_subtitle = f"{len(self.marked)} marked · Esc: clear"
        else:
            panel.border_subtitle = "m: load more" if self.has_more else ""

    def _in_lanes(self) -> bool:
        return self.app.cfg["inbox"]["lanes"] and self._plain_inbox()

    def _plain_inbox(self) -> bool:
        return self.folder is not None and self.folder.role == "inbox" and not self.query_text

    def action_lanes(self) -> None:
        if not self._plain_inbox():
            self.notify("Lanes only sort the inbox")
            return
        cfg = self.app.cfg["inbox"]
        cfg["lanes"] = not cfg["lanes"]
        try:
            save_config({"inbox": {"lanes": cfg["lanes"]}})
        except OSError as error:
            self._error(error)
        self._show_list()

    def _highlighted(self) -> Thread | None:
        index = self.options.highlighted
        return self.rows[index] if index is not None and index < len(self.rows) else None

    def _target(self) -> Thread | None:
        """What an action applies to: the open thread in the reader, else the row."""
        if self.focused is self.reader and self.opened:
            return self.opened
        return self._highlighted()

    def _targets(self) -> list[Thread]:
        """The marked conversations, or the one an action would apply to."""
        if self.marked and self.focused is not self.reader:
            return [t for t in self.threads if t.key in self.marked]
        thread = self._target()
        return [thread] if thread else []

    def action_mark(self) -> None:
        if self.focused is self.reader:
            self.reader.scroll_page_down()
        elif thread := self._highlighted():
            self.marked ^= {thread.key}
            self.options.replace_option_prompt_at_index(self.options.highlighted, self._row(thread))
            if thread is not self.threads[-1]:
                self.options.action_cursor_down()
            self._show_titles()

    def _error(self, error: Exception) -> None:
        self.notify(str(error) or type(error).__name__, severity="error", timeout=8, markup=False)

    # --- reading ---

    @on(OptionList.OptionSelected, "#thread-list")
    def _selected(self) -> None:
        if thread := self._highlighted():
            self._open(thread)

    @work(exclusive=True, group="open")
    async def _open(self, thread: Thread) -> None:
        self.opened, self.emails = thread, []
        self.query_one("#message", Static).update("Loading…")
        self.reader.scroll_home(animate=False)
        self.add_class("reading")
        self.reader.focus()
        try:
            emails, omitted = await in_thread(
                self.client.read_thread, self.folder.name, thread.uids, thread.key
            )
        except Exception as error:
            if self.opened is thread:
                self.query_one("#message", Static).update(f"Couldn't open this message.\n\n{error}")
            return
        if self.opened is not thread:  # archived, or in another folder by now
            return
        self.emails = emails
        self.revisited.add(lasting_key(thread))
        await self.show_emails(emails, omitted, {m.uid for m in thread.messages if m.unread})
        if self.opened is thread and thread.unread and not is_offline(self.client) and self.app.cfg["inbox"]["mark_read_on_open"]:
            self._set_flag(thread, "\\Seen", True)

    def action_back(self) -> None:
        if self.leave_reader_mode():
            return
        search = self.query_one("#search", Input)
        if self.focused is self.reader:
            self.remove_class("reading")
            self.options.focus()
        elif self.marked and self.focused is self.options:
            self.marked.clear()
            self._show_list()
        elif search.has_class("open") or self.query_text:
            search.remove_class("open")
            search.value = ""
            self.options.focus()
            if self.query_text:
                self.query_text = ""
                self._reset_list()
        else:
            self.app.pop_screen()

    def action_toggle_keys(self) -> None:
        self.app.action_cheat_sheet()

    def action_step(self, step: int) -> None:
        if self.focused is self.reader:
            self.reader.scroll_relative(y=3 * step, animate=False)
        elif step > 0:
            self.options.action_cursor_down()
        else:
            self.options.action_cursor_up()

    # --- changing ---

    def _change(self, function, *args) -> None:
        """Send a change that the list already shows; reload if it failed."""
        self.app.changes.add(Change(function, args, self._change_failed))

    def _change_failed(self) -> None:
        if self.is_attached:
            self._load(quiet=True)

    def _show_flag(self, threads: list[Thread], flag: str, on: bool) -> None:
        uids = {uid for thread in threads for uid in thread.uids}
        for message in (*self.messages, *self.returned, *(m for t in threads for m in t.messages)):
            if message.uid in uids:
                if flag == "\\Seen":
                    message.unread = not on
                else:
                    message.starred = on
        self._show_list()

    def _set_flag(self, thread: Thread, flag: str, on: bool) -> None:
        self._set_flags([thread], flag, on)

    def _set_flags(self, threads: list[Thread], flag: str, on: bool) -> None:
        self._show_flag(threads, flag, on)
        for t in threads:
            self._change(self.client.set_flag, self.folder.name, t.uids, t.key, flag, on)

    def _if_sure(self, threads: list[Thread], action: str, change: Callable[[], None]) -> None:
        """Change conversations and clear the marks, asking first if there are many."""

        def answered(sure: bool | None) -> None:
            if sure:
                self.marked.clear()
                change()

        if len(threads) > BIG_BATCH:
            self.app.push_screen(Confirm(f"{action} {count(threads)}?", action), answered)
        elif threads:
            answered(True)

    def _flag_targets(self, threads: list[Thread], flag: str, on: bool, action: str) -> None:
        self._if_sure(threads, action, lambda: self._set_flags(threads, flag, on))

    def action_toggle_unread(self) -> None:
        threads = self._targets()
        read = any(t.unread for t in threads)
        self._flag_targets(threads, "\\Seen", read, "Mark read" if read else "Mark unread")

    def action_toggle_star(self) -> None:
        threads = self._targets()
        star = not all(t.starred for t in threads)
        self._flag_targets(threads, "\\Flagged", star, "Star" if star else "Unstar")

    def action_move(self, role: str) -> None:
        threads = self._targets()
        if not threads:
            return
        if self.folder.role == role or (role == "archive" and self.folder.role != "inbox"):
            self.notify("Already in Trash" if role == "trash" else "Only inbox mail can be archived")
            return
        self._if_sure(
            threads, "Archive" if role == "archive" else "Trash", lambda: self._move(threads, role)
        )

    def _move(self, threads: list[Thread], role: str) -> None:
        self.undos.append(self.hold_moves(threads, role, changes.HOLD_SECONDS))
        what = "" if len(threads) == 1 else f" {count(threads)}"
        done = f"Archived{what}" if role == "archive" else f"Moved{what} to Trash"
        self.notify(f"{done}. U to undo", timeout=max(2, changes.HOLD_SECONDS))

    def hold_moves(self, threads: list[Thread], role: str, hold: float | None) -> Callable[[], int]:
        """Take conversations off the list and send the moves after a delay.

        Returns a function that takes them back, giving how many weren't sent yet.
        """
        place = (self.folder.name, self.query_text)
        gone = {(self.folder.name, uid) for t in threads for uid in t.uids}
        snoozes = {t.key: self._clear_snooze(t) for t in threads}
        self.moved |= gone
        self.messages = [m for m in self.messages if (self.folder.name, m.uid) not in gone]
        self.returned = [m for m in self.returned if (self.folder.name, m.uid) not in gone]
        self._leave_reader(threads)
        self._show_list()

        def put_back(taken: list[Change]) -> None:
            back = [change.thread for change in taken]
            for change in taken:
                if change.snooze:
                    self.app.later.put(change.snooze)
            self.moved -= {(place[0], uid) for t in back for uid in t.uids}
            if back and place == (self.folder.name, self.query_text):
                known = {m.uid for m in self.messages}
                self.messages += [m for t in back for m in t.messages if m.uid not in known]
                self._show_list(back[0].key)

        def send(thread: Thread) -> Change:
            change = Change(
                self.client.move, (place[0], thread.uids, thread.key, role),
                thread=thread, snooze=snoozes[thread.key],
            )

            def failed() -> None:
                if self.is_attached:
                    put_back([change])
                    self._load(quiet=True)
                elif change.snooze:
                    self.app.later.put(change.snooze)

            change.failed = failed
            return self.app.changes.add(change, hold)

        sent = [send(thread) for thread in threads]

        def undo() -> int:
            taken = [change for change in sent if self.app.changes.cancel(change)]
            put_back(taken)
            return len(taken)

        return undo

    def _leave_reader(self, threads: list[Thread]) -> None:
        """Close the open message if its conversation just left the list."""
        if self.opened and self.opened.key in {t.key for t in threads}:
            self.opened, self.emails = None, []
            self.query_one("#message", Static).update("Select a message")
            self.remove_class("reading")
            self.options.focus()

    def action_undo(self) -> None:
        if not self.undos:
            self.notify("Nothing to undo")
        elif restored := self.undos.pop()():
            self.notify("Undone" if restored == 1 else f"Undone for {restored} conversations", timeout=2)
        else:
            self.undos.clear()  # anything before it was sent even earlier
            self.notify(
                "Too late to undo: the change has been sent. Trashed mail is in Trash, "
                "archived mail in " + ("All Mail." if self.app.account.provider_id == "gmail" else "Archive."),
                timeout=6,
            )

    @work(exclusive=True, group="pick")
    async def action_sprint(self) -> None:
        from gmail_tui.tui.screens.sprint import LENGTHS, SprintScreen

        if self.folder is None or self.folder.role != "inbox":
            self.notify("Sprints go through the inbox. Press g to open it")
            return
        threads = self._targets() if self.marked else list(self.threads)
        if not threads:
            self.notify("Nothing to go through")
            return
        index = await self.app.push_screen_wait(
            Pick(f"Sprint through {count(threads)}", [label for label, _ in LENGTHS])
        )
        if index is not None:
            self.marked.clear()
            await self.app.push_screen(SprintScreen(self, threads, LENGTHS[index][1]))

    # --- writing ---

    def _open_email(self) -> Email | None:
        if self.emails:
            return self.emails[0]
        self.notify("Open a message first")
        return None

    def action_compose(self) -> None:
        self.app.push_screen(ComposeScreen())

    def action_reply(self) -> None:
        if email := self._open_email():
            self.app.push_screen(ComposeScreen(compose.reply(email, self.app.account.email)))

    def action_reply_all(self) -> None:
        if email := self._open_email():
            self.app.push_screen(ComposeScreen(compose.reply(email, self.app.account.email, True)))

    def action_forward(self) -> None:
        if email := self._open_email():
            self.app.push_screen(ComposeScreen(compose.forward(email)))

    # --- people and lists ---

    def action_people(self) -> None:
        self.app.push_screen(PeopleScreen())

    def action_person(self) -> None:
        if not (thread := self._target()):
            return
        latest = thread.latest
        sent = self._outgoing()
        people = split_addresses(latest.to)[:1] if sent else [parse_sender(latest.sender)]
        if people and people[0][1]:
            seen = [Record.from_summary(m, self.folder.name, sent) for m in self.messages]
            self.app.push_screen(PersonCard(people[0][1], people[0][0], seen))

    @work(exclusive=True, group="pick")
    async def action_unsubscribe(self) -> None:
        if not (thread := self._target()):
            return
        message = next((m for m in thread.messages if m.list_unsubscribe), None)
        name, address = parse_sender(message.sender) if message else ("", "")
        if not address:
            self.notify("This mail doesn't offer a way to unsubscribe")
            return
        await unsubscribe_from(
            self.app, name or address, address, self.folder.name, message.uid,
            message.list_unsubscribe, spam=self.folder.role == "spam",
        )

    # --- navigation ---

    def _reset_list(self) -> None:
        self.messages, self.returned = [], []
        self.marked.clear()
        # Rows left on screen could be acted on, with UIDs that mean other mail here.
        self.rows, self.threads, self.loaded = [], [], False
        self.options.clear_options()
        self._load()

    def action_refresh(self) -> None:
        self._load()

    def action_more(self) -> None:
        if self.has_more and not self.loading_list:
            self._load(more=True)

    def action_search(self) -> None:
        self.remove_class("reading")
        search = self.query_one("#search", Input)
        search.add_class("open")
        search.focus()

    def action_search_saved(self) -> None:
        from gmail_tui.tui.screens.search import SearchScreen

        self.app.push_screen(SearchScreen(), lambda _: self._refresh_quietly())

    @on(Input.Submitted, "#search")
    def _search(self, event: Input.Submitted) -> None:
        self.query_text = event.value.strip()
        if not self.query_text:
            event.input.remove_class("open")
        self.options.focus()
        self._reset_list()

    @work(exclusive=True, group="pick")
    async def action_folders(self) -> None:
        try:
            folders = await in_thread(self.client.folders)
        except Exception as error:
            self._error(error)
            return
        index = await self.app.push_screen_wait(Pick("Go to folder", [f.label for f in folders]))
        if index is None:
            return
        self.folder = folders[index]
        self.role = self.folder.role
        self.query_text = ""
        self.query_one("#search", Input).value = ""
        self.query_one("#search").remove_class("open")
        self.opened, self.emails = None, []
        self.query_one("#message", Static).update("Select a message")
        self.remove_class("reading")
        self.options.focus()
        self._reset_list()

    @work(exclusive=True, group="pick")
    async def action_attachments(self) -> None:
        files = [item for email in self.emails for item in email.attachments]
        if not files:
            self.notify("No attachments in the open message")
            return
        index = await self.app.push_screen_wait(
            Pick("Save an attachment", [f"{f.filename} ({file_size(f)})" for f in files])
        )
        if index is None:
            return
        folder = Path(self.app.cfg["downloads"]).expanduser()
        try:
            path = await in_thread(save_attachment, files[index], folder)
        except OSError as error:
            self._error(error)
            return
        self.notify(f"Saved to {path}", markup=False)
