import webbrowser
from dataclasses import replace

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.screen import Screen
from textual.widgets import Button, Footer, Input, Label, RadioButton, RadioSet, Static

from gmail_tui import accounts, auth
from gmail_tui.accounts import PROVIDERS, Account, detect_provider
from gmail_tui.tui.screens import welcome
from gmail_tui.tui.tasks import in_thread

TWO_STEP_URL = "https://myaccount.google.com/signinoptions/twosv"

STEPS = {
    "gmail": (
        "Google needs an app password here: a 16-letter code that works only for "
        "this app. Your normal password will be rejected.\n\n"
        "1. Turn on 2-Step Verification. Skip this if it's already on.\n"
        "2. Create an app password. Type any name, such as gmail-tui, and "
        "press Create.\n"
        "3. Copy the code before closing the window. Google shows it only once.\n"
        "4. Paste it below. Spaces don't matter."
    ),
    "yahoo": (
        "Yahoo needs an app password here: a code that works only for this app. "
        "Your normal password will be rejected.\n\n"
        "1. Open Yahoo's security page. Under External connections, choose "
        "Create app password.\n"
        "2. Type any name, such as gmail-tui, and choose Generate password.\n"
        "3. Copy the code before closing the window. Yahoo shows it only once.\n"
        "4. Paste it below."
    ),
}

TROUBLE = {
    "gmail": (
        "Google doesn't offer app passwords if:\n"
        "• 2-Step Verification is off, or uses only security keys\n"
        "• it's a work, school or other organization account\n"
        "• the account has Advanced Protection\n"
        "The README explains how to sign in through the browser instead.\n\n"
        "If a code stops working, make a new one. Google cancels them all when "
        "you change your Google password."
    ),
    "yahoo": (
        "Yahoo decides which accounts can create app passwords, and its support "
        "team can't change that. Try the browser you normally use for Yahoo, not "
        "a private window. If the option still isn't there, your account can't "
        "use this app."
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
            with Horizontal(classes="buttons"):
                yield Button("1. Turn on 2-Step", id="open-two-step")
                yield Button("Create app password", id="open-page")
                yield Button("Not working?", id="trouble")
            yield Static(id="login-trouble")
            yield Input(placeholder="App password", password=True, id="password")
            with Horizontal(classes="buttons"):
                yield Button("Connect", variant="primary", id="connect")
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
        gmail = self.provider_id == "gmail"
        self.query_one("#open-two-step").display = gmail
        self.query_one("#open-page", Button).label = (
            "2. Create app password" if gmail else "1. Open security page"
        )
        provider = PROVIDERS[self.provider_id]
        self.query_one("#login-trouble", Static).update(
            f"{TROUBLE[self.provider_id]}\n\nMore help: {provider.help_url}"
        )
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
        if event.button.id in ("open-page", "open-two-step"):
            create = event.button.id == "open-page"
            url = PROVIDERS[self.provider_id].app_password_url if create else TWO_STEP_URL
            webbrowser.open(url)
            self._status(f"Opened {url}\nIf no browser appeared, open that address yourself.")
            self.query_one("#password" if create else "#open-page").focus()
        elif event.button.id == "trouble":
            self.query_one("#login-trouble").toggle_class("open")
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
            # Signing in again keeps the account's name and signature.
            saved = next((a for a in accounts.load_accounts() if a.email == email), None)
            account = replace(
                saved or Account(email, self.provider_id),
                provider_id=self.provider_id, auth=method,
            )
            self._login(account, password)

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
            first = not accounts.load_accounts()
            accounts.save_active(account)
        except Exception as error:
            text = str(error)
            if (
                isinstance(error, auth.AuthError)
                and account.auth == "password" and account.provider_id == "gmail"
                and len(secret) != 16
            ):
                text += f"\nYou entered {len(secret)} characters. Google app passwords have 16."
            self._status(text, error=True)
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
        if first and welcome.is_due():
            self.app.call_later(self.app.action_welcome)
