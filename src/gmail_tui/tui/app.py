import asyncio
from pathlib import Path

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.color import Color
from textual.theme import Theme

from gmail_tui import accounts, search, store
from gmail_tui.accounts import Account
from gmail_tui.client import MailClient
from gmail_tui.config import CUSTOM, DEFAULT_CONFIG, load_config
from gmail_tui.offline import CachedClient
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.login import LoginScreen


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
        variables={"text-muted": colors["text_muted"], "border": colors["border"]},
    )


class GmailApp(App):
    TITLE = "Gmail TUI"
    CSS_PATH = Path(__file__).parent / "app.tcss"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (100, "-wide")]
    BINDINGS = [Binding("ctrl+q", "quit", "Quit", show=False)]

    def __init__(self) -> None:
        super().__init__()
        self.cfg, self.config_warning = load_config()
        self.account: Account | None = None
        self.client: MailClient | None = None
        self.known_addresses: dict[str, None] = {}
        self.pending = 0  # changes still on their way to the server
        self.register_theme(make_theme("purple", DEFAULT_CONFIG["theme"]))

    def apply_colors(self, scheme: str, colors: dict) -> None:
        if scheme == CUSTOM:
            # Re-registering doesn't restyle an active theme, so alternate names.
            name = "custom-b" if self.theme == "custom-a" else "custom-a"
            self.register_theme(make_theme(name, colors))
            self.theme = name
        else:
            self.theme = scheme if scheme in self.available_themes else "purple"

    def on_mount(self) -> None:
        self.apply_colors(self.cfg["color_scheme"], self.cfg["theme"])
        if self.config_warning:
            self.notify(self.config_warning, severity="warning", timeout=10, markup=False)
        self.apply_offline()
        saved = accounts.load_accounts()
        if saved:
            self.use_account(saved[0])
        self.push_screen(HomeScreen())
        if not saved:
            self.push_screen(LoginScreen())

    def make_client(self, account: Account, secret: str | None = None) -> MailClient:
        return CachedClient(
            MailClient(account, secret), self._mail_store(account), self.cfg["offline"]["fetch_ahead"]
        )

    def _mail_store(self, account: Account) -> store.Store:
        options = self.cfg["offline"]
        if options["save_mail"]:
            return store.open_store(account.email, options["max_mb"])
        return store.no_store()

    def apply_offline(self) -> None:
        """Follow the settings for saved mail. Turning it off deletes what was saved."""
        if not self.cfg["offline"]["save_mail"]:
            store.delete_all()
        if isinstance(self.client, CachedClient):
            self.client.store = self._mail_store(self.account)
            self.client.fetch_ahead = self.cfg["offline"]["fetch_ahead"]

    def clear_saved_mail(self) -> None:
        store.delete_all()
        for account in accounts.load_accounts():
            search.forget(account.email, recent_only=True)
        self.apply_offline()

    def use_account(self, account: Account | None, client: MailClient | None = None) -> None:
        self.account = account
        self.client = client or (self.make_client(account) if account else None)
        self.known_addresses = {}

    async def action_quit(self) -> None:
        self._quit()

    @work(exclusive=True, group="quit")
    async def _quit(self) -> None:
        if isinstance(self.screen, Confirm):
            return
        unsent = any(isinstance(s, ComposeScreen) and s.edited for s in self.screen_stack)
        if unsent and not self.pending and not await self.push_screen_wait(
            Confirm("Quit and discard your unsent message?", "Quit")
        ):
            return
        if self.pending:
            self.notify("Finishing up…")
            for _ in range(100):
                if not self.pending:
                    break
                await asyncio.sleep(0.1)
        self.exit()
