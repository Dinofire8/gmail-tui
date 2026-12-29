import re
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import compose
from gmail_tui.client import Folder
from gmail_tui.insights import Record
from gmail_tui.models import (
    Attachment, Email, Summary, Thread, display_name, group_threads, parse_sender, split_addresses,
)
from gmail_tui.tui.offline import OfflineBar, is_offline, saved_list
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Pick
from gmail_tui.tui.screens.people import PeopleScreen, PersonCard
from gmail_tui.tui.screens.unsubscribe import unsubscribe_from
from gmail_tui.tui.screens.invite import CalendarActions, banner
from gmail_tui.tui.tasks import in_thread


def short_date(date: datetime) -> str:
    now = datetime.now()
    if date.date() == now.date():
        return f"{date:%H:%M}"
    return f"{date:%b} {date.day}" if date.year == now.year else f"{date:%Y-%m-%d}"


def thread_row(thread: Thread, outgoing: bool) -> Table:
    latest = thread.latest
    if outgoing:
        who = "To: " + ", ".join(n or a for n, a in split_addresses(latest.to))
    else:
        who = display_name(latest.sender)
    if len(thread.messages) > 1:
        who += f" ({len(thread.messages)})"
    style = "bold" if thread.unread else ""
    row = Table.grid(expand=True, padding=(0, 1, 0, 0))
    row.add_column(width=1)
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    row.add_column(justify="right", no_wrap=True)
    row.add_row("●" if thread.unread else "", Text(who, style), Text(short_date(latest.date)))
    row.add_row(
        "★" if thread.starred else "", Text(latest.subject or "(no subject)", style or "dim"), ""
    )
    return row


def render_thread(emails: list[Email], omitted: int) -> Text:
    text = Text()
    for index, email in enumerate(emails):
        if index:
            text.append("\n\n" + "━" * 40 + "\n\n", "dim")
        text.append(f"{email.subject or '(no subject)'}\n", "bold")
        for label, value in (("From", email.sender), ("To", email.to), ("Cc", email.cc), ("Date", email.date)):
            if value:
                text.append(f"{label}: ", "dim")
                text.append(f"{value}\n")
        text.append_text(banner(email))
        for item in email.attachments:
            text.append(f"📎 {item.filename} ({file_size(item)})\n", "italic")
        text.append("\n")
        for line in (email.body or "(no text in this message)").split("\n"):
            text.append(line + "\n", "dim" if line.startswith(">") else "")
    if omitted:
        text.append(f"\n{omitted} older messages in this conversation aren't shown.", "dim italic")
    return text


def file_size(item: Attachment) -> str:
    return f"{max(1, round(len(item.data) / 1024)):,} KB"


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


class MailScreen(CalendarActions, Screen):
    BINDINGS = [
        ("question_mark", "toggle_keys", "All keys"),
        ("escape", "back", "Back"),
        ("c", "compose", "Compose"),
        ("r", "reply", "Reply"),
        ("a", "reply_all", "Reply all"),
        ("f", "forward", "Forward"),
        ("e", "move('archive')", "Archive"),
        ("d", "move('trash')", "Trash"),
        ("u", "toggle_unread", "Read/unread"),
        ("s", "toggle_star", "Star"),
        ("slash", "search", "Search"),
        Binding("ctrl+f", "search_saved", "Search saved mail", priority=True),
        ("g", "folders", "Folders"),
        ("l", "links", "Links"),
        ("v", "attachments", "Save files"),
        ("p", "person", "Person"),
        ("P", "people", "People"),
        ("x", "unsubscribe", "Unsubscribe"),
        ("m", "more", "Load more"),
        ("i", "calendar", "Calendar"),
        ("E", "make_event", "Make event"),
        ("I", "invite", "Invitation"),
        ("ctrl+r,f5", "refresh", "Refresh"),
        ("D", "app.drafts", "Drafts"),
        ("O", "app.outbox", "Outbox"),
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
        self.opened: Thread | None = None
        self.emails: list[Email] = []
        self.moved: set[tuple[str, int]] = set()  # hidden even if a slow fetch returns them

    def compose(self) -> ComposeResult:
        yield Header()
        yield OfflineBar()
        with Horizontal(id="panes"):
            with Vertical(id="list-panel"):
                yield Input(placeholder="Search, then Enter", id="search")
                yield OptionList(id="thread-list")
            with VerticalScroll(id="reader"):
                yield Static("Select a message", id="message", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.client = self.app.client
        self.title = self.app.account.email
        self.options = self.query_one("#thread-list", OptionList)
        self.reader = self.query_one("#reader", VerticalScroll)
        self.options.focus()
        self._load()
        seconds = self.app.cfg["inbox"]["refresh_seconds"]
        if seconds:
            self.set_interval(max(30, seconds), self._refresh_quietly)

    # --- list ---

    def _refresh_quietly(self) -> None:
        if not (self.query_text or self.loading_list or self.app.pending) and self.folder:
            self._load(quiet=True)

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
            panel.border_title = "Couldn't load"
            if not quiet:
                self._error(error)
            return
        finally:
            self.loading_list = False
        found = [m for m in found if (self.folder.name, m.uid) not in self.moved]
        known = {m.uid for m in self.messages}
        if quiet and self.folder.role == "inbox":
            new = [m for m in found if m.unread and m.uid > max(known, default=0)]
            if new:
                self.notify(
                    display_name(new[-1].sender) if len(new) == 1 else f"{len(new)} messages",
                    title="New mail", markup=False,
                )
        self.messages = (
            self.messages + [m for m in found if m.uid not in known] if more else found
        )
        for message in found:
            for _, addr in split_addresses(message.sender, message.to):
                self.app.known_addresses[addr] = None
        self._show_list()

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

    def _show_list(self) -> None:
        current = self._highlighted()
        index = self.options.highlighted or 0
        self.threads = group_threads(self.messages)
        self.options.clear_options()
        self.options.add_options(
            [Option(thread_row(t, self._outgoing())) for t in self.threads]
            or [Option("Nothing here", disabled=True)]
        )
        if self.threads:
            keys = [t.key for t in self.threads]
            if current and current.key in keys:
                index = keys.index(current.key)
            self.options.highlighted = min(index, len(self.threads) - 1)
        unread = sum(t.unread for t in self.threads)
        panel = self.query_one("#list-panel")
        name = f"“{self.query_text}” in {self.folder.label}" if self.query_text else self.folder.label
        panel.border_title = Text(f"{name} · {unread} unread" if unread else name).markup
        panel.border_subtitle = "m: load more" if self.has_more else ""

    def _highlighted(self) -> Thread | None:
        index = self.options.highlighted
        return self.threads[index] if index is not None and index < len(self.threads) else None

    def _target(self) -> Thread | None:
        """What an action applies to: the open thread in the reader, else the row."""
        if self.focused is self.reader and self.opened:
            return self.opened
        return self._highlighted()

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
            self.query_one("#message", Static).update(f"Couldn't open this message.\n\n{error}")
            return
        self.emails = emails
        self.query_one("#message", Static).update(render_thread(emails, omitted))
        if thread.unread and not is_offline(self.client) and self.app.cfg["inbox"]["mark_read_on_open"]:
            self._set_flag(thread, "\\Seen", True)

    def action_back(self) -> None:
        search = self.query_one("#search", Input)
        if self.focused is self.reader:
            self.remove_class("reading")
            self.options.focus()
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
        if self.query("HelpPanel"):
            self.app.action_hide_help_panel()
        else:
            self.app.action_show_help_panel()

    def action_step(self, step: int) -> None:
        if self.focused is self.reader:
            self.reader.scroll_relative(y=3 * step, animate=False)
        elif step > 0:
            self.options.action_cursor_down()
        else:
            self.options.action_cursor_up()

    # --- changing ---

    @work(group="change")
    async def _change(self, function, *args) -> None:
        """Send a change that the list already shows; reload if it failed."""
        self.app.pending += 1
        try:
            await in_thread(function, *args)
        except Exception as error:
            self._error(error)
            self.moved.clear()
            self._load(quiet=True)
        finally:
            self.app.pending -= 1

    def _set_flag(self, thread: Thread, flag: str, on: bool) -> None:
        uids = set(thread.uids)
        for message in (*self.messages, *thread.messages):
            if message.uid in uids:
                if flag == "\\Seen":
                    message.unread = not on
                else:
                    message.starred = on
        self._show_list()
        self._change(self.client.set_flag, self.folder.name, thread.uids, thread.key, flag, on)

    def action_toggle_unread(self) -> None:
        if thread := self._target():
            self._set_flag(thread, "\\Seen", thread.unread)

    def action_toggle_star(self) -> None:
        if thread := self._target():
            self._set_flag(thread, "\\Flagged", not thread.starred)

    def action_move(self, role: str) -> None:
        thread = self._target()
        if not thread:
            return
        if self.folder.role == role or (role == "archive" and self.folder.role != "inbox"):
            self.notify("Already in Trash" if role == "trash" else "Only inbox mail can be archived")
            return
        uids = set(thread.uids)
        self.messages = [m for m in self.messages if m.uid not in uids]
        if self.opened and self.opened.key == thread.key:
            self.opened, self.emails = None, []
            self.query_one("#message", Static).update("Select a message")
            self.remove_class("reading")
            self.options.focus()
        self.moved |= {(self.folder.name, uid) for uid in uids}
        self._show_list()
        self.notify("Archived" if role == "archive" else "Moved to Trash", timeout=2)
        self._change(self.client.move, self.folder.name, thread.uids, thread.key, role)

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
        self.messages = []
        self.options.highlighted = None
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
    async def action_links(self) -> None:
        links = list(dict.fromkeys(link for email in self.emails for link in email.links))
        if not links:
            self.notify("No links in the open message")
            return
        # Lead with the real host, so a misleading label can't hide it.
        rows = [f"{urlsplit(url).hostname or url}  {label or url}"[:200] for label, url in links]
        index = await self.app.push_screen_wait(Pick("Open a link in your browser", rows))
        if index is not None:
            webbrowser.open(links[index][1])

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
