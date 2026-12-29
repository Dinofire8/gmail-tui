import webbrowser

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Label, RadioButton, RadioSet, Static

from gmail_tui import accounts, auth
from gmail_tui.accounts import PROVIDERS, Account, detect_provider
from gmail_tui.tui.tasks import in_thread

STEPS = {
    "gmail": (
        "Gmail needs an app password: a 16-letter code just for this app.\n"
        "1. Turn on 2-Step Verification, if you haven't already\n"
        "2. Open the app password page, name it anything, and copy the code\n"
        "3. Paste it below"
    ),
    "yahoo": (
        "Yahoo needs an app password: a code just for this app.\n"
        "1. Open Yahoo's security page and choose Generate app password\n"
        "2. Name it anything, and copy the code\n"
        "3. Paste it below"
    ),
}


class LoginScreen(Screen[bool]):
    BINDINGS = [("escape", "dismiss(False)", "Back")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="login-box", can_focus=False):
            yield Label("Add an account")
            yield Input(placeholder="you@gmail.com or you@yahoo.com", id="email")
            with RadioSet(id="provider"):
                for provider in PROVIDERS.values():
                    yield RadioButton(
                        provider.name, id=provider.id, value=provider.id == "gmail"
                    )
            yield Static(STEPS["gmail"], id="login-steps")
            yield Input(placeholder="App password", password=True, id="password")
            yield Input(placeholder="Your name, shown to recipients (optional)", id="name")
            with Horizontal(classes="buttons"):
                yield Button("Connect", variant="primary", id="connect")
                yield Button("Get app password", id="open-page")
                yield Button("Sign in with Google", id="google")
            yield Static(id="login-status", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#email").focus()
        self._show_provider()

    @property
    def provider_id(self) -> str:
        pressed = self.query_one(RadioSet).pressed_button
        return pressed.id if pressed else "gmail"

    def _show_provider(self) -> None:
        self.query_one("#login-steps", Static).update(STEPS[self.provider_id])
        self.query_one("#google").display = (
            self.provider_id == "gmail" and auth.oauth_client_file() is not None
        )

    def _status(self, text: str, error: bool = False) -> None:
        status = self.query_one("#login-status", Static)
        status.set_class(error, "error")
        status.update(text)

    @on(Input.Changed, "#email")
    def _detect(self, event: Input.Changed) -> None:
        provider = detect_provider(event.value)
        if provider:
            self.query_one(f"#{provider}", RadioButton).value = True

    @on(RadioSet.Changed)
    def _provider_changed(self) -> None:
        self._show_provider()

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "email":
            self.query_one("#password").focus()
        else:
            self._connect("password")

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "open-page":
            url = PROVIDERS[self.provider_id].app_password_url
            webbrowser.open(url)
            self._status(f"Opened {url}")
            self.query_one("#password").focus()
        elif event.button.id == "google":
            self._connect("oauth")
        else:
            self._connect("password")

    def _connect(self, method: str) -> None:
        email = self.query_one("#email", Input).value.strip().lower()
        password = "".join(self.query_one("#password", Input).value.split())
        if not all(email.rpartition("@")[::2]):
            self._status("Enter your full email address.", error=True)
            self.query_one("#email").focus()
        elif method == "password" and not password:
            self._status("Enter the app password.", error=True)
            self.query_one("#password").focus()
        else:
            name = self.query_one("#name", Input).value.strip()
            self._login(Account(email, self.provider_id, method, name), password)

    @work(exclusive=True)
    async def _login(self, account: Account, secret: str) -> None:
        buttons = self.query("#connect, #google")
        buttons.set(disabled=True)
        try:
            if account.auth == "oauth":
                self._status("Finish signing in to Google in your browser…")
                secret = await in_thread(auth.google_login, account.email)
            self._status(f"Connecting to {account.provider.name}…")
            client = self.app.make_client(account, secret)
            await in_thread(client.check)
            in_keyring = await in_thread(auth.save_secret, account.email, secret)
            accounts.save_active(account)
        except Exception as error:
            self._status(str(error), error=True)
            return
        finally:
            buttons.set(disabled=False)
        self.app.use_account(account, client)
        if not in_keyring:
            self.app.notify(
                "No system keyring found, so the login is in a private file in "
                "~/.config/gmail-tui instead.",
                severity="warning", timeout=10,
            )
        self.app.notify(f"Signed in as {account.email}", markup=False)
        self.dismiss(True)
