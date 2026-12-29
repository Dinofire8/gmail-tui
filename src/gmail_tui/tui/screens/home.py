from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Footer, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui.config import VERSION

ASCII = """
  ██████╗ ███╗   ███╗ █████╗ ██╗██╗      ████████╗██╗   ██╗██╗
 ██╔════╝ ████╗ ████║██╔══██╗██║██║      ╚══██╔══╝██║   ██║██║
 ██║  ███╗██╔████╔██║███████║██║██║         ██║   ██║   ██║██║
 ██║   ██║██║╚██╔╝██║██╔══██║██║██║         ██║   ██║   ██║██║
 ╚██████╔╝██║ ╚═╝ ██║██║  ██║██║███████╗    ██║   ╚██████╔╝██║
  ╚═════╝ ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝╚══════╝    ╚═╝    ╚═════╝ ╚═╝
"""


class HomeScreen(Screen):
    BINDINGS = [
        ("1", "open('inbox')", "Inbox"),
        ("2", "open('sent')", "Sent"),
        ("3", "open('compose')", "Compose"),
        ("4", "open('accounts')", "Accounts"),
        ("5", "open('settings')", "Settings"),
        ("D", "app.drafts", "Drafts"),
        ("O", "app.outbox", "Outbox"),
        ("i", "open('insights')", "Insights"),
        ("A", "open('autopilot')", "Autopilot"),
        ("B", "open('edition')", "Daily Edition"),
        ("q", "app.quit", "Quit"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="home-box"):
            yield Static(ASCII, id="ascii-art", markup=False)
            yield Static(id="home-account", markup=False)
            yield OptionList(
                Option("1  Inbox", id="inbox"),
                Option("2  Sent", id="sent"),
                Option("3  Compose", id="compose"),
                Option("4  Accounts", id="accounts"),
                Option("5  Settings", id="settings"),
                Option("D  Drafts", id="drafts"),
                Option("O  Outbox", id="outbox"),
                Option("i  Insights", id="insights"),
                Option("A  Autopilot", id="autopilot"),
                Option("B  Daily Edition", id="edition"),
                Option("q  Quit", id="quit"),
                id="menu",
            )
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#menu").focus()

    def on_screen_resume(self) -> None:
        account = self.app.account
        who = f"{account.email} ({account.provider.name})" if account else "Not signed in"
        self.query_one("#home-account", Static).update(f"v{VERSION} · {who}")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_open(event.option.id)

    def action_open(self, target: str) -> None:
        from gmail_tui.tui.screens.accounts import AccountsScreen
        from gmail_tui.tui.screens.compose import ComposeScreen
        from gmail_tui.tui.screens.inbox import MailScreen
        from gmail_tui.tui.screens.insights import InsightsScreen
        from gmail_tui.tui.screens.login import LoginScreen
        from gmail_tui.tui.screens.settings import SettingsScreen

        if target == "quit":
            self.run_worker(self.app.action_quit())
        elif target == "drafts":
            self.app.action_drafts()
        elif target == "outbox":
            self.app.action_outbox()
        elif target == "accounts":
            self.app.push_screen(AccountsScreen())
        elif target == "settings":
            self.app.push_screen(SettingsScreen())
        elif self.app.account is None:
            self.app.push_screen(LoginScreen())
        elif target == "insights":
            self.app.push_screen(InsightsScreen())
        elif target == "autopilot":
            self.app.action_autopilot()
        elif target == "edition":
            self.app.action_edition()
        elif target == "compose":
            self.app.push_screen(ComposeScreen())
        else:
            self.app.push_screen(MailScreen(target))
