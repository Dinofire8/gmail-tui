"""Going from one account to another, or to all of them."""

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList
from textual.widgets.option_list import Option

from gmail_tui import accents, accounts
from gmail_tui.accounts import Account
from gmail_tui.client import Folder
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unified import describe

ALL = "*"  # what the switcher returns for the combined inbox


def badges_for(found: list[Account]) -> dict[str, accents.Badge]:
    return accents.badges([a.email for a in found], accents.load())


def chip(badge: accents.Badge) -> Text:
    return Text(f" {badge.letter} ", badge.style)


def by_name(found: list[Account]) -> list[Account]:
    """An order that stays the same whichever account is active."""
    return sorted(found, key=lambda a: a.email)


class Switcher(ModalScreen[str | None]):
    """Every account with its unread mail. Returns an address, ALL or None."""

    BINDINGS = [
        ("escape", "dismiss(None)", "Cancel"),
        Binding("grave_accent,j", "step(1)", "Next", show=False),
        Binding("k", "step(-1)", "Previous", show=False),
        *(Binding(str(n), f"jump({n})", show=False) for n in range(10)),
    ]
    DEFAULT_CSS = """
    Switcher .dialog { width: 64; border-subtitle-color: $text-muted; }
    """

    def __init__(self, found: list[Account], here: str) -> None:
        """`here` is what's on screen now: an address or ALL."""
        super().__init__()
        self.found = by_name(found)
        self.here = here
        self.places = [ALL, *(a.email for a in self.found)]
        self.badges = badges_for(self.found)
        self.unread = {e: n for e, n in self.app.mail_watch.unread.items() if e in self.places}
        self.notes: dict[str, str] = {}
        self.waiting = {a.email for a in self.found}

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Go to")
            yield OptionList(*(Option(self._line(place)) for place in self.places))

    def on_mount(self) -> None:
        self.query_one(".dialog").border_subtitle = "` or 0-9 to choose · Enter"
        self.query_one(OptionList).highlighted = self.places.index(self.here)
        for account in self.found:
            self._count(account)

    def _line(self, place: str) -> Table:
        number = self.places.index(place)
        if place == ALL:
            mark, name = Text(" ∗ ", "bold reverse"), "All inboxes"
            known = [self.unread[e] for e in self.places if e in self.unread]
            total, waiting, note = sum(known) if known else None, bool(self.waiting), ""
        else:
            mark, name = chip(self.badges[place]), place
            total, waiting = self.unread.get(place), place in self.waiting
            note = self.notes.get(place, "")
        count = "…" if total is None and waiting else f"{total} unread" if total else ""
        if note:
            count = f"{count} · {note}" if count else note
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=1)
        row.add_column(width=3)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True)
        row.add_row(
            Text(str(number) if number < 10 else "", "dim"), mark,
            Text(name + ("  ‹ here" if place == self.here else ""), "bold" if total else ""),
            Text(count, "bold" if total and not note else "dim"),
        )
        return row

    @work(group="count")
    async def _count(self, account: Account) -> None:
        email = account.email
        try:
            client = self.app.client_for(account)
            folder = await in_thread(client.folder, "inbox")
            self.unread[email] = await in_thread(client.unread_count, folder.name)
            self.app.mail_watch.unread[email] = self.unread[email]
            if getattr(client, "offline", False):
                self.notes[email] = "offline"
        except Exception as error:
            self.notes[email] = describe(error)
        self.waiting.discard(email)
        options = self.query_one(OptionList)
        for place in (ALL, email):
            options.replace_option_prompt_at_index(self.places.index(place), self._line(place))

    def action_step(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.highlighted = ((options.highlighted or 0) + step) % len(self.places)

    def action_jump(self, number: int) -> None:
        if number < len(self.places):
            self.dismiss(self.places[number])

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.places[event.option_index])


def _show(app, screen) -> None:
    from gmail_tui.tui.screens.home import HomeScreen

    while not isinstance(app.screen, HomeScreen):
        app.pop_screen()
    app.push_screen(screen)


def open_all(app) -> None:
    from gmail_tui.tui.screens.all_inboxes import AllInboxesScreen

    _show(app, AllInboxesScreen([app.client_for(a) for a in by_name(accounts.load_accounts())]))


def open_account(app, account: Account, folder: Folder | None = None) -> None:
    """Make an account the active one and show its inbox or another folder."""
    from gmail_tui.tui.screens.inbox import MailScreen

    if account != app.account:
        accounts.save_active(account)
        app.use_account(account)
    _show(app, MailScreen(folder.role if folder else "inbox", folder=folder))


class SwitchActions:
    """What the mail and home screens can do with accounts. Hidden if there's only one."""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "switch" or (action == "open" and parameters == ("all",)):
            return self.app.several
        return super().check_action(action, parameters)

    def place(self) -> str:
        """What the switcher marks as being on screen."""
        return self.app.account.email

    @work(exclusive=True, group="pick")
    async def action_switch(self) -> None:
        found = accounts.load_accounts()
        choice = await self.app.push_screen_wait(Switcher(found, self.place()))
        if choice == ALL:
            open_all(self.app)
        elif choice:
            open_account(self.app, next(a for a in found if a.email == choice))
