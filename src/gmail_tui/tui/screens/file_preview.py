"""One file, shown large without opening it."""

from collections.abc import Callable

from rich.console import Group
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from gmail_tui import unified
from gmail_tui.calendar import invites
from gmail_tui.models import Attachment, Summary, Thread
from gmail_tui.shelf.files import readable_size
from gmail_tui.shelf.preview import Preview, preview, to_text
from gmail_tui.tui.file_view import draw, fact_table, forward_files, save_files
from gmail_tui.tui.screens.dialogs import Pick
from gmail_tui.tui.screens.invite import InviteCard
from gmail_tui.tui.tasks import in_thread


class FilePreview(ModalScreen[str | None]):
    """Returns "forward" or "open" if that was asked for."""

    BINDINGS = [
        ("escape,q", "dismiss(None)", "Close"),
        ("v", "save", "Save"),
        ("f", "answer('forward')", "Forward"),
        ("o", "answer('open')", "Open the message"),
        ("I", "event", "Answer or add the event"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]
    CSS = """
    FilePreview .dialog { width: 95%; height: 90%; max-height: 90%; padding: 1 2; border-subtitle-color: $text-muted; }
    FilePreview #file-view { height: 1fr; }
    FilePreview #file-text { height: auto; }
    """

    def __init__(
        self, name: str, load: Callable[[], Attachment], client, sender: str,
        waiting: str = "", facts: list[tuple[str, str]] | None = None, inside: bool = False,
    ) -> None:
        """`load` runs in a thread. `inside` is for when the message is open already."""
        super().__init__()
        self.file_name = name
        self.load = load
        self.client = client
        self.sender = sender
        self.waiting = waiting or "Loading…"
        self.facts = facts or []
        self.inside = inside
        self.item: Attachment | None = None
        self.shown: Preview | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as box:
            box.border_title = Text(self.file_name).markup
            box.border_subtitle = "Esc closes"
            with VerticalScroll(id="file-view"):
                yield Static(self.waiting, id="file-text", markup=False)

    def on_mount(self) -> None:
        self.query_one("#file-view").focus()
        self._load()

    @work(exclusive=True)
    async def _load(self) -> None:
        try:
            item = await in_thread(self.load)
            self.shown = await in_thread(preview, item.filename, item.content_type, item.data)
        except Exception as error:
            self.query_one("#file-text", Static).update(f"Couldn't get this file.\n\n{error}")
            return
        self.item = item
        keys = ["v save", "f forward"]
        if self.shown.look == "events":
            keys.append("I calendar")
        if not self.inside:
            keys.append("o open message")
        self.query_one(".dialog").border_subtitle = " · ".join([*keys, "Esc close"])
        self._paint()

    def on_resize(self) -> None:
        self.call_after_refresh(self._paint)

    def _paint(self) -> None:
        if not self.shown:
            return
        view = self.query_one("#file-view")
        about = " · ".join(p for p in (self.shown.label, readable_size(len(self.item.data))) if p)
        facts = [*self.facts, ("What", about[:1].upper() + about[1:]), *self.shown.facts]
        width = max(10, view.content_size.width - 2)
        parts = draw(self.shown, self.app, width, max(6, view.content_size.height - len(facts) - 1))
        self.query_one("#file-text", Static).update(Group(fact_table(facts), Text(), *parts))

    def action_step(self, step: int) -> None:
        self.query_one("#file-view").scroll_relative(y=3 * step, animate=False)

    @work(exclusive=True, group="save")
    async def action_save(self) -> None:
        if self.item:
            await save_files(self.app, [lambda: self.item])

    def action_answer(self, answer: str) -> None:
        if self.item and not (answer == "open" and self.inside):
            self.dismiss(answer)

    def action_event(self) -> None:
        if not self.shown or self.shown.look != "events":
            return
        if invite := invites.read(to_text(self.item.data)):
            self.app.push_screen(InviteCard(invite, self.sender, self.client))
        else:
            self.notify("This event can't be added")


class FileActions:
    """What the mail screen can do with files."""

    @work(exclusive=True, group="pick")
    async def action_preview(self) -> None:
        files = [(item, email) for email in self.emails for item in email.attachments]
        if not files:
            self.notify("No attachments in the open message")
            return
        client, index = self._open_source().client, 0
        if len(files) > 1:
            index = await self.app.push_screen_wait(Pick(
                "Look at an attachment",
                [f"{item.filename} ({readable_size(len(item.data))})" for item, _ in files],
            ))
        if index is None:
            return
        item, email = files[index]
        answer = await self.app.push_screen_wait(
            FilePreview(item.filename, lambda: item, client, email.sender, inside=True)
        )
        if answer == "forward":
            forward_files(self.app, [item], client.account)

    def action_shelf(self) -> None:
        from gmail_tui.tui.screens.shelf import ShelfScreen

        self.app.push_screen(ShelfScreen(self.client), self._back_from_shelf)

    def _back_from_shelf(self, undos: list | None) -> None:
        """Hide what was moved to Trash there. U still takes it back."""
        if self.folder is None:
            return
        found = self._moved_on_shelf()
        if not found:
            self._refresh_quietly()
            return
        self.hidden_for |= found
        leaving = set().union(*found.values())
        self.moved |= leaving
        self.messages = [m for m in self.messages if (self.folder.name, m.uid) not in leaving]
        self._show_list()

        def bring_back(undo) -> int:
            taken = undo()
            queue = self.app.changes
            for change in [c for c in self.hidden_for if c not in queue.held and c not in queue.sending]:
                self.moved -= self.hidden_for.pop(change)
            self.loaded = False  # so what comes back isn't announced as new mail
            self._load(quiet=True)
            return taken

        self.undos += [lambda undo=undo: bring_back(undo) for undo in undos or []]

    def _moved_on_shelf(self) -> dict:
        """The listed messages that each unfinished move takes away.

        Gmail's files are found in All Mail, where a message has another number than in this folder.
        """
        def same(message: Summary) -> tuple:
            return message.thread_key, message.date, message.sender, message.subject

        listed = {}
        for message in self.messages:
            source = self.source_of(Thread(message.thread_key, [message]))
            place = (self.folder.name, message.uid)
            listed.setdefault((source.client, source.folder, source.thread.latest.uid), set()).add(place)
            if source.client.account.provider_id == "gmail":
                listed.setdefault((source.client, same(source.thread.latest)), set()).add(place)
        found = {}
        for client in unified.members(self.client):
            for change in self.app.changes.moves(client):
                keys = [(client, change.args[0], uid) for uid in change.args[1]]
                if client.account.provider_id == "gmail":
                    keys += [(client, same(m)) for m in change.thread.messages]
                places = set().union(*(listed.get(key, set()) for key in keys)) - self.moved
                if places:
                    found[change] = places
        return found
