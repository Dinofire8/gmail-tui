from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui.config import VERSION
from gmail_tui.tui.calendar_watch import NextUp
from gmail_tui.tui.switching import SwitchActions, open_all

ASCII = """
  ██████╗ ███╗   ███╗ █████╗ ██╗██╗      ████████╗██╗   ██╗██╗
 ██╔════╝ ████╗ ████║██╔══██╗██║██║      ╚══██╔══╝██║   ██║██║
 ██║  ███╗██╔████╔██║███████║██║██║         ██║   ██║   ██║██║
 ██║   ██║██║╚██╔╝██║██╔══██║██║██║         ██║   ██║   ██║██║
 ╚██████╔╝██║ ╚═╝ ██║██║  ██║██║███████╗    ██║   ╚██████╔╝██║
  ╚═════╝ ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝╚══════╝    ╚═╝    ╚═════╝ ╚═╝
"""


class HomeScreen(SwitchActions, Screen):
    BINDINGS = [
        # What's in the menu isn't repeated in the footer.
        Binding("1", "open('inbox')", "Inbox", show=False),
        Binding("2", "open('sent')", "Sent", show=False),
        Binding("3", "open('compose')", "Compose", show=False),
        Binding("4", "open('accounts')", "Accounts", show=False),
        Binding("5", "open('settings')", "Settings", show=False),
        Binding("D", "app.drafts", "Drafts", show=False),
        Binding("O", "app.outbox", "Outbox", show=False),
        Binding("6", "open('insights')", "Insights", show=False),
        ("ctrl+f", "open('search')", "Search saved mail"),
        Binding("i", "open('calendar')", "Calendar", show=False),
        Binding("A", "open('autopilot')", "Autopilot", show=False),
        Binding("B", "open('edition')", "Daily Edition", show=False),
        Binding("0", "open('all')", "All inboxes", show=False),
        ("grave_accent", "switch", "Switch account"),
        Binding("C", "app.ask_claude", "Ask Claude", show=False),
        Binding("H", "open('shelf')", "The Shelf", show=False),
        ("question_mark", "app.cheat_sheet", "All keys"),
        ("q", "app.quit", "Quit"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="home-box"):
            yield Static(ASCII, id="ascii-art", markup=False)
            yield Static(id="home-account", markup=False)
            yield NextUp(id="home-next", markup=False)
            yield OptionList(
                Option("1  Inbox", id="inbox"),
                Option("2  Sent", id="sent"),
                Option("3  Compose", id="compose"),
                Option("4  Accounts", id="accounts"),
                Option("5  Settings", id="settings"),
                Option("6  Insights", id="insights"),
                Option("D  Drafts", id="drafts"),
                Option("O  Outbox", id="outbox"),
                Option("i  Calendar", id="calendar"),
                Option("A  Autopilot", id="autopilot"),
                Option("B  Daily Edition", id="edition"),
                Option("H  The Shelf", id="shelf"),
                Option("q  Quit", id="quit"),
                id="menu",
            )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#menu").focus()

    def action_step(self, step: int) -> None:
        menu = self.query_one("#menu", OptionList)
        menu.action_cursor_down() if step > 0 else menu.action_cursor_up()

    def on_screen_resume(self) -> None:
        account = self.app.account
        who = f"{account.email} ({account.provider.name})" if account else "Not signed in"
        self.app.calendar_watch.tick()
        if self.app.several:
            who += " · ` switches"
        self.query_one("#home-account", Static).update(f"v{VERSION} · {who}")
        self._offer_all(self.app.several)
        self.refresh_bindings()
        self.call_after_refresh(self.app.open_link)

    def _offer_all(self, offer: bool) -> None:
        """Have All inboxes in the menu if there's more than one."""
        menu = self.query_one("#menu", OptionList)
        ids = [option.id for option in menu.options]
        if offer and "all" not in ids:
            options, index = list(menu.options), menu.highlighted or 0
            menu.clear_options()
            menu.add_options([Option("0  All inboxes", id="all"), *options])
            menu.highlighted = index + 1
        elif not offer and "all" in ids:
            menu.remove_option("all")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_open(event.option.id)

    def action_open(self, target: str) -> None:
        from gmail_tui.tui.screens.accounts import AccountsScreen
        from gmail_tui.tui.screens.calendar import CalendarScreen
        from gmail_tui.tui.screens.compose import ComposeScreen
        from gmail_tui.tui.screens.inbox import MailScreen
        from gmail_tui.tui.screens.insights import InsightsScreen
        from gmail_tui.tui.screens.login import LoginScreen
        from gmail_tui.tui.screens.search import SearchScreen
        from gmail_tui.tui.screens.settings import SettingsScreen
        from gmail_tui.tui.screens.shelf import ShelfScreen

        if target == "quit":
            self.run_worker(self.app.action_quit())
        elif target == "drafts":
            self.app.action_drafts()
        elif target == "outbox":
            self.app.action_outbox()
        elif target == "accounts":
            self.app.push_screen(AccountsScreen())
        elif target == "calendar":
            self.app.push_screen(CalendarScreen())
        elif target == "settings":
            self.app.push_screen(SettingsScreen())
        elif self.app.account is None:
            self.app.push_screen(LoginScreen())
        elif target == "all":
            open_all(self.app)
        elif target == "insights":
            self.app.push_screen(InsightsScreen())
        elif target == "shelf":
            self.app.push_screen(ShelfScreen())
        elif target == "search":
            self.app.push_screen(SearchScreen())
        elif target == "autopilot":
            self.app.action_autopilot()
        elif target == "edition":
            self.app.action_edition()
        elif target == "compose":
            self.app.push_screen(ComposeScreen())
        else:
            self.app.push_screen(MailScreen(target))
