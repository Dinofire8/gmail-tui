from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.screen import Screen
from textual.widgets import Footer, Header, OptionList, Static

from gmail_tui import accounts, auth, search, store
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.login import LoginScreen
from gmail_tui.tui.switching import badges_for
from gmail_tui.tui.tasks import in_thread


class AccountsScreen(Screen):
    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("a", "add", "Add account"),
        ("d", "remove", "Remove"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        yield OptionList(id="accounts")
        yield Static(
            "Enter switches to an account. Your name and signature are in Settings.",
        )
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Accounts"

    def on_screen_resume(self) -> None:
        self._reload()

    def _reload(self) -> None:
        self.saved = accounts.load_accounts()
        options = self.query_one(OptionList)
        options.clear_options()
        badges = badges_for(self.saved)
        options.add_options([
            Content.assemble(
                "● " if a == self.app.account else "  ",
                (f" {badges[a.email].letter} ", badges[a.email].style) if self.app.several else "",
                f"{' ' if self.app.several else ''}{a.email}  ({a.provider.name})",
            )
            for a in self.saved
        ])
        if self.saved:
            options.highlighted = 0
        options.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        account = self.saved[event.option_index]
        if account != self.app.account:
            accounts.save_active(account)
            self.app.use_account(account)
        self.app.pop_screen()

    def action_step(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    def action_add(self) -> None:
        self.app.push_screen(LoginScreen())

    @work
    async def action_remove(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is None:
            return
        account = self.saved[index]
        waiting = sum(s.account == account.email for s in self.app.sender.items)
        note = (
            f"\n\n{waiting} message{'' if waiting == 1 else 's'} in the Outbox won't be sent from it."
            if waiting else ""
        )
        if not await self.app.push_screen_wait(Confirm(
            f"Remove {account.email} from this app? Your mail isn't affected.{note}", "Remove"
        )):
            return
        try:
            await in_thread(auth.delete_secret, account.email)
        except auth.AuthError as error:
            self.notify(str(error), severity="error", markup=False)
            return
        accounts.remove_account(account.email)
        self.app.drop_client(account.email)
        store.delete_store(account.email)
        search.forget(account.email)
        if account == self.app.account:
            left = accounts.load_accounts()
            self.app.use_account(left[0] if left else None)
        self._reload()
