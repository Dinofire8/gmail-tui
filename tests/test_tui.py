from datetime import datetime

import pytest
from textual.widgets import Input, OptionList, Select, Static, Switch, TextArea

from gmail_tui import accounts, auth, config, drafts
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.client import Folder, MailError
from gmail_tui.models import Attachment, Email, Summary
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.cheatsheet import CheatSheetScreen
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.login import LoginScreen
from gmail_tui.tui.screens.settings import SettingsScreen
from gmail_tui.tui.screens.welcome import WelcomeScreen


class FakeClient:
    def __init__(self, account, secret=None):
        self.account, self.secret = account, secret
        self.calls, self.sent, self.fail = [], [], None
        self.mail = [
            Summary(i, f"Person {i} <p{i}@x.com>", "me@gmail.com", f"[bold]Subject {i}[/nope]",
                    datetime(2026, 1, i), str(i), unread=i == 3)
            for i in (1, 2, 3)
        ]

    def check(self):
        if self.secret == "wrong":
            raise AuthError("Gmail rejected the login")

    def folders(self):
        return [Folder("INBOX", "Inbox", "inbox"), Folder("Sent", "Sent", "sent")]

    def folder(self, role):
        return next(f for f in self.folders() if f.role == role)

    def list_messages(self, folder, limit, offset=0, query=""):
        self.calls.append(("list", folder, query))
        return list(self.mail) if folder == "INBOX" else [], False

    def read_thread(self, folder, uids, key):
        uid = uids[0]
        return [Email(uid, f"Subject {uid}", f"p{uid}@x.com", "me@gmail.com", message_id="<1@x>",
                      body="see [/red] [link=x] https://x.test/", links=[("", "https://x.test/")],
                      attachments=[Attachment("a.txt", "text/plain", b"hi")])], 0

    def set_flag(self, *args):
        self.calls.append(("flag", *args))

    def move(self, folder, uids, key, role):
        if self.fail:
            raise MailError(self.fail)
        self.calls.append(("move", folder, uids, role))
        self.mail = [m for m in self.mail if m.uid not in uids]

    def send(self, message):
        if self.fail:
            raise MailError(self.fail)
        self.sent.append(message)

    def save_sent(self, message):
        pass


class App(GmailApp):
    def make_client(self, account, secret=None):
        return FakeClient(account, secret)


async def settle(pilot):
    for _ in range(5):
        await pilot.pause(0.03)


@pytest.fixture
async def inbox():
    accounts.save_active(Account("me@gmail.com", "gmail"))
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, MailScreen)
        yield pilot


async def test_first_run_login():
    app = App()
    async with app.run_test(size=(100, 45)) as pilot:
        assert isinstance(app.screen, LoginScreen)
        app.screen.query_one("#email", Input).value = "Me@Yahoo.com"
        await pilot.pause()
        assert app.screen.provider_id == "yahoo"
        password = app.screen.query_one("#password", Input)
        password.focus()
        password.value = "wrong"
        await pilot.press("enter")
        await settle(pilot)
        assert "rejected" in str(app.screen.query_one("#login-status", Static).content)
        assert accounts.load_accounts() == []
        password.value = "abcd efgh"
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, WelcomeScreen)
        await pilot.press("escape")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
    assert accounts.load_accounts() == [Account("me@yahoo.com", "yahoo")]
    assert auth.load_secret("me@yahoo.com") == "abcdefgh"


async def test_read_marks_seen_and_shows_brackets(inbox):
    screen = inbox.app.screen
    await inbox.press("enter")
    await settle(inbox)
    text = str(screen.query_one("#message", Static).content)
    assert "[/red] [link=x]" in text and "a.txt" in text
    assert ("flag", "INBOX", [3], "3", "\\Seen", True) in inbox.app.client.calls
    assert not screen.threads[0].unread


async def test_archive_and_failure_restores(inbox):
    app, screen = inbox.app, inbox.app.screen
    await inbox.press("j", "e")
    await settle(inbox)
    assert ("move", "INBOX", [2], "archive") in app.client.calls
    assert [t.latest.uid for t in screen.threads] == [3, 1]
    app.client.fail = "offline"
    await inbox.press("d")
    await settle(inbox)
    assert [t.latest.uid for t in screen.threads] == [3, 1]


async def test_reply_failure_stays_in_outbox_then_sends(inbox):
    app = inbox.app
    app.cfg["compose"]["undo_seconds"] = 0
    await inbox.press("enter")
    await settle(inbox)
    await inbox.press("r")
    await settle(inbox)
    assert isinstance(app.screen, ComposeScreen)
    await inbox.press("h", "e", "y")
    app.client.fail = "offline"
    await inbox.press("ctrl+s")
    await settle(inbox)
    assert isinstance(app.screen, MailScreen) and app.client.sent == []
    app.client.fail = None
    await inbox.press("O")
    await settle(inbox)
    await inbox.press("s")
    await settle(inbox)
    [message] = app.client.sent
    assert message["To"] == "p3@x.com" and message["In-Reply-To"] == "<1@x>"
    assert message.get_content().startswith("hey")


async def test_closing_keeps_only_edited_messages(inbox):
    app = inbox.app
    await inbox.press("c")
    await settle(inbox)
    await inbox.press("escape")
    await settle(inbox)
    assert isinstance(app.screen, MailScreen)
    await inbox.press("c")
    await settle(inbox)
    assert drafts.drafts() == []
    await inbox.press("x", "escape")
    await settle(inbox)
    assert isinstance(app.screen, MailScreen)
    assert [d.draft.to for d in drafts.drafts()] == ["x"]


async def test_search_types_letters_and_escape_clears(inbox):
    app = inbox.app
    await inbox.press("slash", "d", "e", "enter")
    await settle(inbox)
    assert app.client.calls[-1] == ("list", "INBOX", "de")
    await inbox.press("escape")
    await settle(inbox)
    assert app.client.calls[-1] == ("list", "INBOX", "")
    assert isinstance(app.screen, MailScreen)


async def test_folder_picker_and_empty_folder(inbox):
    screen = inbox.app.screen
    await inbox.press("g")
    await settle(inbox)
    await inbox.press("j", "enter")
    await settle(inbox)
    assert screen.folder.name == "Sent"
    assert screen.query_one("#thread-list", OptionList).option_count == 1
    await inbox.press("enter", "e", "d", "u", "s")


async def test_narrow_terminal_shows_one_pane(inbox):
    await inbox.resize_terminal(70, 30)
    await settle(inbox)
    screen = inbox.app.screen
    assert not screen.query_one("#reader").display
    await inbox.press("enter")
    await settle(inbox)
    assert screen.query_one("#reader").display and not screen.query_one("#list-panel").display
    await inbox.press("escape")
    await settle(inbox)
    assert screen.query_one("#list-panel").display


async def test_remove_account():
    accounts.save_active(Account("me@gmail.com", "gmail"))
    auth.save_secret("me@gmail.com", "x")
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("4")
        await settle(pilot)
        await pilot.press("d")
        await settle(pilot)
        await pilot.click("#confirm")
        await settle(pilot)
        assert app.account is None
    assert accounts.load_accounts() == [] and auth.load_secret("me@gmail.com") is None


async def test_quit_keeps_the_message_being_written(inbox):
    app = inbox.app
    await inbox.press("question_mark")
    await settle(inbox)
    assert isinstance(app.screen, CheatSheetScreen)
    await inbox.press("question_mark", "c")
    await settle(inbox)
    await inbox.press("x", "ctrl+q")
    await settle(inbox)
    assert not app.is_running
    assert [d.draft.to for d in drafts.drafts()] == ["x"]


async def test_login_help_and_length_hint():
    app = App()
    async with app.run_test(size=(100, 60)) as pilot:
        screen = app.screen
        await pilot.click("#trouble")
        await pilot.pause()
        assert screen.query_one("#login-trouble").display
        screen.query_one("#email", Input).value = "me@gmail.com"
        screen.query_one("#password", Input).value = "wrong"
        await pilot.click("#connect")
        await settle(pilot)
        assert "5 characters" in str(screen.query_one("#login-status", Static).content)


@pytest.fixture
async def settings():
    accounts.save_active(Account("me@gmail.com", "gmail"))
    app = App()
    async with app.run_test(size=(110, 70)) as pilot:
        await pilot.press("5")
        await settle(pilot)
        assert isinstance(app.screen, SettingsScreen)
        yield pilot


async def test_settings_save_and_apply(settings):
    app, screen = settings.app, settings.app.screen
    screen.query_one("#scheme", Select).value = "nord"
    await settle(settings)
    assert app.theme == "nord"
    screen.query_one("#mark_read_on_open", Switch).value = False
    screen.query_one("#name", Input).value = "Me"
    screen.query_one("#signature", TextArea).text = "Cheers"
    await settings.press("ctrl+s")
    await settle(settings)
    assert isinstance(app.screen, HomeScreen)
    assert config.load_config()[0] == app.cfg and app.cfg["color_scheme"] == "nord"
    assert accounts.load_accounts() == [Account("me@gmail.com", "gmail", "password", "Me", "Cheers")]
    await settings.press("1")
    await settle(settings)
    await settings.press("enter")
    await settle(settings)
    assert not [c for c in app.client.calls if c[0] == "flag"]
    await settings.press("r")
    await settle(settings)
    assert "-- \nCheers" in app.screen.query_one(TextArea).text


async def test_settings_custom_colors(settings):
    app, screen = settings.app, settings.app.screen
    screen.query_one("#scheme", Select).value = "custom"
    await settle(settings)
    for color in ("#ff0000", "#00ff00"):
        screen.query_one("#color-primary", Input).value = color
        await settle(settings)
        assert app.current_theme.primary == color
        assert screen.query_one("Select SelectCurrent") is not None
    screen.query_one("#color-primary", Input).value = "nope"
    await settings.press("ctrl+s")
    await settle(settings)
    assert app.screen is screen and not config.CONFIG_PATH.exists()


async def test_settings_discard_restores_colors(settings):
    app, screen = settings.app, settings.app.screen
    screen.query_one("#scheme", Select).value = "nord"
    await settle(settings)
    await settings.press("escape")
    await settle(settings)
    await settings.click("#confirm")
    await settle(settings)
    assert isinstance(app.screen, HomeScreen) and app.theme == "purple"
    await settings.press("5")
    await settle(settings)
    await settings.press("escape")
    await settle(settings)
    assert isinstance(app.screen, HomeScreen)


async def test_login_again_keeps_name_and_signature():
    old = Account("me@gmail.com", "gmail", "password", "Me", "Cheers")
    accounts.save_active(old)
    app = App()
    async with app.run_test(size=(100, 34)) as pilot:
        app.push_screen(LoginScreen())
        await settle(pilot)
        app.screen.query_one("#email", Input).value = "me@gmail.com"
        app.screen.query_one("#password", Input).value = "abcd efgh ijkl mnop"
        await pilot.click("#connect")  # must be on screen without scrolling
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
    assert accounts.load_accounts() == [old]
