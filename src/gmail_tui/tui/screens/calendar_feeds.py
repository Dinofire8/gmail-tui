from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Footer, Header, Input, Label, OptionList, Static

from gmail_tui.calendar import feeds
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.tasks import in_thread

HELP = """\
See a Google, Yahoo or other online calendar here, read-only.

Google: on calendar.google.com, open Settings, choose the calendar on the left, and copy \
"Secret address in iCal format".
Yahoo: next to the calendar's name, choose Share, then copy the link to import into a calendar app (ICS).

Anyone with that address can read the calendar, so gmail-tui keeps it in your keyring and never shows it."""


class AddFeed(ModalScreen[bool]):
    BINDINGS = [("escape", "dismiss(False)", "Cancel")]

    def __init__(self) -> None:
        super().__init__()
        self.adding = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="add-feed"):
            yield Label("Subscribe to a calendar")
            yield Input(placeholder="Name, such as Work", id="feed-name", max_length=40)
            yield Input(placeholder="Address: https:// or webcal://", id="feed-address", password=True)
            yield Static(id="feed-status", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Subscribe", id="subscribe", variant="primary")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "feed-name":
            self.focus_next()
        else:
            self._subscribe()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(False)
        else:
            self._subscribe()

    @work
    async def _subscribe(self) -> None:
        if self.adding:
            return
        self.adding = True
        status = self.query_one("#feed-status", Static)
        status.update("Downloading…")
        try:
            feed, in_keyring = await in_thread(
                feeds.subscribe, self.query_one("#feed-name", Input).value,
                self.query_one("#feed-address", Input).value,
            )
        except feeds.FeedError as error:
            status.update(str(error))
            return
        except Exception:  # never show an error that could hold the address
            status.update("Couldn't save the subscription.")
            return
        finally:
            self.adding = False
        if in_keyring:
            self.app.notify(f"Added {feed.name}", markup=False)
        else:
            self.app.notify(
                "There's no system keyring, so its address was saved in a file only you can read.",
                severity="warning", timeout=10,
            )
        self.dismiss(True)


class FeedsScreen(Screen[None]):
    BINDINGS = [
        ("escape", "dismiss(None)", "Back"),
        ("a", "add", "Add"),
        ("d", "remove", "Remove"),
        ("r", "update_all", "Refresh"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        yield OptionList(id="feeds")
        yield Static(HELP, id="feeds-help", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "Calendar subscriptions"
        self._list()

    def _list(self) -> None:
        self.saved = feeds.load_feeds()
        problems = self.app.calendar_watch.problems
        options = self.query_one("#feeds", OptionList)
        options.clear_options()
        options.add_options([
            Content(f.name + (f"\n  {problems[f.id]}" if f.id in problems else "")) for f in self.saved
        ])
        options.display = bool(self.saved)
        if self.saved:
            options.highlighted = 0
            options.focus()

    @work(exclusive=True)
    async def action_add(self) -> None:
        if await self.app.push_screen_wait(AddFeed()):
            self._list()

    @work(exclusive=True)
    async def action_remove(self) -> None:
        index = self.query_one("#feeds", OptionList).highlighted
        if not self.saved or index is None:
            return
        feed = self.saved[index]
        if not await self.app.push_screen_wait(Confirm(
            f"Stop showing {feed.name}? The calendar itself isn't affected.", "Remove"
        )):
            return
        try:
            await in_thread(feeds.unsubscribe, feed)
        except Exception as error:
            self.notify(str(error), severity="error", markup=False)
        self._list()

    @work(exclusive=True)
    async def action_update_all(self) -> None:
        self.notify("Refreshing…", timeout=2)
        await self.app.calendar_watch.refresh()
        self._list()
