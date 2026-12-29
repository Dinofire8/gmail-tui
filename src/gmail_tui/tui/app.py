import asyncio
from pathlib import Path

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.color import Color
from textual.theme import Theme

from gmail_tui import accounts, people
from gmail_tui.accounts import Account
from gmail_tui.client import MailClient
from gmail_tui.config import CUSTOM, DEFAULT_CONFIG, load_config
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.login import LoginScreen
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
        saved = accounts.load_accounts()
        if saved:
            self.use_account(saved[0])
        self.push_screen(HomeScreen())
        if not saved:
            self.push_screen(LoginScreen())

    def make_client(self, account: Account, secret: str | None = None) -> MailClient:
        return MailClient(account, secret)

    def use_account(self, account: Account | None, client: MailClient | None = None) -> None:
        self.account = account
        self.client = client or (self.make_client(account) if account else None)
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
