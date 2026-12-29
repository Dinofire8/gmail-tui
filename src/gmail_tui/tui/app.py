import asyncio
import threading
from pathlib import Path

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.color import Color
from textual.screen import ModalScreen
from textual.theme import Theme

from gmail_tui import accounts, jsonfile, mailto, omarchy, people, search, store
from gmail_tui.accounts import Account
from gmail_tui.client import MailClient
from gmail_tui.config import CUSTOM, DEFAULT_CONFIG, load_config
from gmail_tui.offline import CachedClient
from gmail_tui.tui import keys, rescue
from gmail_tui.tui.mail_watch import MailWatch
from gmail_tui.tui.palette import Commands
from gmail_tui.tui.screens.cheatsheet import CheatSheetScreen
from gmail_tui.tui.autopilot import Pilot
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.calendar_watch import CalendarWatch
from gmail_tui.later import Later
from gmail_tui.tui.changes import ChangeQueue
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.login import LoginScreen
from gmail_tui.tui.screens.saved import DraftsScreen, OutboxScreen
from gmail_tui.tui.screens.welcome import WelcomeScreen
from gmail_tui.tui.sending import Sender, quit_question
from gmail_tui.tui.tasks import in_thread


def make_theme(name: str, colors: dict) -> Theme:
    return Theme(
        name=name,
        primary=colors["primary"],
        secondary=colors["secondary"],
        accent=colors["highlight"],
        background=colors["background"],
        surface=colors["surface"],
        panel=colors["surface"],
        foreground=colors["text"],
        dark=Color.parse(colors["background"]).brightness < 0.5,
        error=colors.get("error"),
        warning=colors.get("warning"),
        success=colors.get("success"),
        variables={"text-muted": colors["text_muted"], "border": colors["border"]},
    )


class GmailApp(App):
    TITLE = "Gmail TUI"
    CSS_PATH = [Path(__file__).parent / name for name in ("app.tcss", "calendar.tcss")]
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (100, "-wide")]
    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", show=False),
        Binding("ctrl+z", "undo_send", "Undo send", show=False),
        Binding("ctrl+p", "command_palette", "Commands", show=False, priority=True),
        Binding("question_mark", "cheat_sheet", "All keys", show=False),
    ]
    COMMANDS = {Commands}
    lasting = True  # files are still there after closing
    is_demo = False

    def __init__(self) -> None:
        keys.name_all(type(self))
        super().__init__()
        self.cfg, self.config_warning = load_config()
        self.account: Account | None = None
        self.client: MailClient | None = None
        self.clients: dict[str, MailClient] = {}  # one for each account that's been used
        self.clients_lock = threading.Lock()
        self.several = False  # more than one account
        self.known_addresses: dict[str, None] = {}
        self.pending = 0  # changes still on their way to the server
        self.sender = Sender(self)
        self.mail_watch = MailWatch(self)
        self.omarchy_stamp: tuple | None = None
        self.link = ""  # a mailto: link to open once there's an account
        self.calendar_watch = CalendarWatch(self)
        self.changes = ChangeQueue(self)
        self.later = Later(lambda text: self.notify(text, severity="warning", markup=False))
        self.pilot = Pilot(self)
        self.register_theme(make_theme("purple", DEFAULT_CONFIG["theme"]))

    def apply_colors(self, scheme: str, colors: dict) -> None:
        if scheme == omarchy.OMARCHY:
            self.omarchy_stamp = omarchy.stamp()
            colors = omarchy.load()
        if scheme in (CUSTOM, omarchy.OMARCHY) and colors:
            # Re-registering doesn't restyle an active theme, so alternate names.
            name = f"{scheme}-b" if self.theme == f"{scheme}-a" else f"{scheme}-a"
            self.register_theme(make_theme(name, colors))
            self.theme = name
        else:
            self.theme = scheme if scheme in self.available_themes else "purple"

    def _follow_omarchy(self) -> None:
        if not self.theme.startswith("omarchy-"):
            return
        stamp = omarchy.stamp()
        # While Omarchy is switching there may be no theme for a moment.
        if stamp and stamp != self.omarchy_stamp and omarchy.load():
            self.apply_colors(omarchy.OMARCHY, {})

    def _tell_damaged(self) -> None:
        """Say which files couldn't be read. Any part of the app may come across one."""
        while jsonfile.notices:
            self.notify(jsonfile.notices.pop(0), severity="warning", timeout=20, markup=False)

    def _handle_exception(self, error: Exception) -> None:
        """Textual would print the variables too, with mail and addresses in them."""
        self._return_code = 1
        if self._exception is None:
            self._exception = error
            self._exception_event.set()
            self._exit_renderables.append(rescue.crashed(self, error))
        self._close_messages_no_wait()

    def on_mount(self) -> None:
        self.apply_colors(self.cfg["color_scheme"], self.cfg["theme"])
        if self.config_warning:
            self.notify(self.config_warning, severity="warning", timeout=10, markup=False)
        self.apply_keys()
        self.apply_offline()
        saved = accounts.load_accounts()
        if saved:
            self.use_account(saved[0])
        self.push_screen(HomeScreen())
        self.calendar_watch.start()
        if not saved:
            self.push_screen(LoginScreen())
        self.sender.start()
        self.mail_watch.start()
        self.set_interval(2, self._follow_omarchy)
        self.set_interval(1, self._tell_damaged)
        self.pilot.start()

    def make_client(self, account: Account, secret: str | None = None) -> MailClient:
        return CachedClient(
            MailClient(account, secret), self._mail_store(account), self.cfg["offline"]["fetch_ahead"]
        )

    def client_for(self, account: Account) -> MailClient:
        """The account's client, so every screen shares one connection. Works in any thread."""
        with self.clients_lock:
            client = self.clients.get(account.email)
            if client is None:
                client = self.clients[account.email] = self.make_client(account)
            elif client.account != account:
                client.account = account  # its name or signature changed
            return client

    def drop_client(self, email: str) -> None:
        """Forget an account that was removed."""
        with self.clients_lock:
            client = self.clients.pop(email, None)
        self.several = len(accounts.load_accounts()) > 1
        if close := getattr(client, "close", None):
            threading.Thread(target=close, daemon=True).start()

    def _mail_store(self, account: Account) -> store.Store:
        options = self.cfg["offline"]
        if options["save_mail"]:
            return store.open_store(account.email, options["max_mb"])
        return store.no_store()

    def apply_offline(self) -> None:
        """Follow the settings for saved mail. Turning it off deletes what was saved."""
        if not self.cfg["offline"]["save_mail"]:
            store.delete_all()
        for client in list(self.clients.values()):
            if isinstance(client, CachedClient):
                client.store = self._mail_store(client.account)
                client.fetch_ahead = self.cfg["offline"]["fetch_ahead"]

    def clear_saved_mail(self) -> None:
        store.delete_all()
        for account in accounts.load_accounts():
            search.forget(account.email, recent_only=True)
        self.apply_offline()

    def use_account(self, account: Account | None, client: MailClient | None = None) -> None:
        self.account = account
        self.several = len(accounts.load_accounts()) > 1
        if account and client:  # just signed in, maybe with a new password
            self.drop_client(account.email)
            self.clients[account.email] = client
        self.client = self.client_for(account) if account else None
        self.known_addresses = {}
        self.load_known_addresses()

    @work(exclusive=True, group="addresses")
    async def load_known_addresses(self) -> None:
        """Offer people from the mail history while typing an address."""
        if account := self.account:
            everyone = await in_thread(people.load, account.email)
            if self.account == account:
                known = dict.fromkeys(people.suggestions(everyone))
                self.known_addresses = known | self.known_addresses

    def apply_keys(self) -> None:
        if wrong := keys.problems(self, self.cfg["keys"]):
            self.notify(
                "\n".join(f"• {line}" for line in wrong), title="Check the keys in config.json",
                severity="warning", timeout=15, markup=False,
            )
        self.set_keymap(self.cfg["keys"])

    def action_cheat_sheet(self) -> None:
        self.push_screen(CheatSheetScreen(keys.screen_section(self.screen)))

    def action_welcome(self) -> None:
        self.push_screen(WelcomeScreen())

    def action_command_palette(self) -> None:
        if not isinstance(self.screen, ModalScreen):  # a question comes first
            super().action_command_palette()

    def action_drafts(self) -> None:
        self.push_screen(DraftsScreen())

    def action_outbox(self) -> None:
        self.push_screen(OutboxScreen())

    def action_autopilot(self) -> None:
        from gmail_tui.tui.screens.autopilot import AutopilotScreen
        if self.client:
            self.push_screen(AutopilotScreen())

    def action_edition(self) -> None:
        from gmail_tui.tui.screens.edition import EditionScreen
        if self.client:
            self.push_screen(EditionScreen())

    def open_link(self) -> None:
        """Start the message a mailto: link asks for. Nothing is saved or sent by itself."""
        if not self.link or not self.account or isinstance(self.screen, ModalScreen):
            return
        link, self.link = self.link, ""
        try:
            found = mailto.parse(link)
        except ValueError as error:
            self.notify(str(error), severity="error", timeout=10, markup=False)
            return
        self.push_screen(ComposeScreen(found.draft, written=True))
        self.notify(found.note, timeout=10, markup=False)

    @work(exclusive=True, group="claude")
    async def action_ask_claude(self) -> None:
        from gmail_tui.tui.claude import ask_claude

        await ask_claude(self)

    def action_undo_send(self) -> None:
        if self.sender.can_undo_by_key() and not isinstance(self.screen, ModalScreen):
            self.run_worker(self.sender.undo(), group="undo", exclusive=True)

    async def action_quit(self) -> None:
        self._quit()

    @work(exclusive=True, group="quit")
    async def _quit(self) -> None:
        if isinstance(self.screen, (Confirm, Choice)):
            return
        kept = True
        for screen in self.screen_stack:
            if isinstance(screen, ComposeScreen):
                kept = await screen.keep() and kept
        if not kept and not await self.push_screen_wait(
            Confirm("Your draft can't be saved. Quit and lose the changes?", "Quit")
        ):
            return
        if question := quit_question(self.sender):
            answer = await self.push_screen_wait(question)
            if answer == "send" and not await self.sender.send_now(self.sender.leaving()):
                return
            if answer not in ("send", "quit"):
                return
        self.changes.flush()
        if self.pending:
            self.notify("Finishing up…")
            left, tries = self.pending, 0
            # Give up after 10 seconds without progress, but give a message on its
            # way a minute, or nobody knows if it was sent.
            while self.pending and tries < (600 if self.sender.active else 100):
                await asyncio.sleep(0.1)
                tries = tries + 1 if self.pending >= left else 0
                left = self.pending
        self.exit()
