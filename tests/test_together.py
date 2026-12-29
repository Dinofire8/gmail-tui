"""Features that were built apart, used together the way a person would."""

import email
import email.policy
import threading
import time
from datetime import datetime

import pytest
from test_triage_tui import ME, Client, inbox, keys, shown, text_of  # noqa: F401
from test_tui import settle
from textual.widgets import Button, OptionList

from gmail_tui import accounts, config, models, templates
from gmail_tui.accounts import Account
from gmail_tui.client import Folder, MailError
from gmail_tui.compose import Draft
from gmail_tui.drafts import Saved
from gmail_tui.models import Summary, Thread
from gmail_tui.store import Hit
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.offline import OfflineBar
from gmail_tui.tui.screens.cheatsheet import CheatSheetScreen
from gmail_tui.tui.screens.calendar import CalendarScreen
from gmail_tui.tui.screens.accounts import AccountsScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.search import ResultScreen


class SlowClient(Client):
    """Waits at the gate before listing Sent or opening a message."""

    gate: threading.Event

    def __init__(self, account, secret=None):
        super().__init__(account, secret)
        self.gate = threading.Event()
        self.gate.set()
        self.sent_mail = [
            Summary(i, ME, f"Friend {i} <f{i}@example.com>", f"Sent {i}", datetime(2026, 1, i), f"<s{i}@x>", unread=True)
            for i in range(1, 7)
        ]

    def list_messages(self, folder, *args, **options):
        if folder == "Sent":
            self.gate.wait(10)
        return super().list_messages(folder, *args, **options)

    def read_thread(self, *args):
        self.gate.wait(10)
        return super().read_thread(*args)


@pytest.fixture
async def slow():
    accounts.save_active(Account(ME, "gmail"))

    class App(GmailApp):
        def make_client(self, account, secret=None):
            return SlowClient(account, secret)

    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("1")
        await settle(pilot)
        for message in app.client.mail:
            message.unread = True
        await keys(pilot, "ctrl+r")
        yield pilot
        app.client.gate.set()


async def go_to_sent(pilot):
    await keys(pilot, "g")
    await pilot.press("j", "enter")
    await pilot.pause()
    assert pilot.app.screen.folder.name == "Sent"


# --- acting on the right mail ---


async def test_rows_of_the_last_folder_cant_be_trashed_while_the_next_one_loads(slow):
    app = slow.app
    app.client.gate.clear()
    await go_to_sent(slow)
    await slow.press("j", "j", "d")
    app.client.gate.set()
    await settle(slow)
    assert app.client.made("move") == []
    assert len(shown(app.screen)) == 6


async def test_message_that_opens_after_changing_folder_is_dropped(slow):
    app = slow.app
    app.client.gate.clear()
    await slow.press("enter")
    await go_to_sent(slow)
    app.client.gate.set()
    await settle(slow)
    assert app.screen.emails == [] and app.client.made("flag") == []
    assert text_of(app.screen, "#message") == "Select a message"


async def test_message_archived_while_it_loads_is_not_shown(slow):
    app = slow.app
    app.client.gate.clear()
    await slow.press("enter")
    await slow.press("e")
    app.client.gate.set()
    await settle(slow)
    assert app.screen.emails == [] and app.client.made("flag") == []


async def test_search_result_has_its_row_selected(inbox):  # noqa: F811
    app = inbox.app
    message = app.client.mail[1]
    app.push_screen(ResultScreen(
        Hit("INBOX", "Inbox", "inbox", message, "", "", ""), Thread(message.thread_key, [message]),
    ))
    await settle(inbox)
    await settle(inbox)
    assert app.screen._highlighted().key == message.thread_key
    await inbox.press("tab")
    assert app.screen._target().key == message.thread_key


async def test_archived_mail_stays_hidden_after_switching_account_and_back(inbox):  # noqa: F811
    app = inbox.app
    first = app.account
    await keys(inbox, "e", "escape")
    app.use_account(Account("other@example.com", "gmail"))
    app.use_account(first)
    await keys(inbox, "1")
    assert shown(app.screen) == [5, 4, 3, 2, 1]


async def test_rules_wait_for_what_the_user_just_did(inbox):  # noqa: F811
    app, runs = inbox.app, []

    async def run():
        runs.append(1)

    app.pilot.run = run
    await keys(inbox, "d")
    app.pilot.soon()
    app.pilot.tick()
    await inbox.pause()
    assert not runs  # or a rule could archive what is about to go to Trash
    await keys(inbox, "U")
    app.pilot.tick()
    await inbox.pause()
    assert runs


async def test_refresh_put_off_by_rules_happens_afterwards(inbox):  # noqa: F811
    app = inbox.app
    app.pending += 1
    app.screen._refresh_quietly()
    app.client.mail.pop()
    app.pending -= 1
    app.screen._catch_up()
    await settle(inbox)
    assert shown(app.screen) == [5, 4, 3, 2, 1] and not app.screen.refresh_late


# --- losing the connection ---


async def test_list_loads_by_itself_after_starting_offline(monkeypatch):
    monkeypatch.setattr(OfflineBar, "RETRY", 0)
    monkeypatch.setattr(OfflineBar, "TICK", 0.05)
    accounts.save_active(Account(ME, "gmail"))

    class Offline(Client):
        offline = True
        saved_at = None

        def folder(self, role):
            if self.offline:
                raise MailError("Can't reach Gmail")
            return super().folder(role)

        def check(self):
            if self.reachable:
                self.offline = False
            else:
                raise MailError("Can't reach Gmail")

        reachable = False

    class App(GmailApp):
        def make_client(self, account, secret=None):
            return Offline(account, secret)

    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await keys(pilot, "1")
        panel = app.screen.query_one("#list-panel")
        assert panel.border_title == "Couldn't load" and not panel.border_subtitle
        app.client.reachable = True
        for _ in range(100):
            await pilot.pause(0.05)
            if app.screen.threads:
                break
        assert shown(app.screen) == [6, 5, 4, 3, 2, 1]
        assert not any(n.title == "New mail" for n in app._notifications)


async def test_first_mail_in_an_empty_inbox_is_announced(inbox):  # noqa: F811
    app = inbox.app
    kept, app.client.mail = app.client.mail, []
    await keys(inbox, "ctrl+r")
    app.client.mail = [kept[0]]
    kept[0].unread = True
    app.screen._refresh_quietly()
    await settle(inbox)
    assert any(n.title == "New mail" for n in app._notifications)


# --- accounts and menus ---


async def test_removing_an_account_mentions_mail_that_is_waiting(inbox):  # noqa: F811
    app = inbox.app
    app.sender.add(Saved(ME, Draft(), "queued", send_at=time.time() + 9999, id="x"))
    app.push_screen(AccountsScreen())
    await settle(inbox)
    await inbox.press("d")
    await settle(inbox)
    assert isinstance(app.screen, Confirm)
    assert "1 message in the Outbox won't be sent" in app.screen.question


async def test_j_and_k_move_in_every_list(inbox):  # noqa: F811
    app = inbox.app
    await inbox.press("escape")
    menu = app.screen.query_one("#menu", OptionList)
    await inbox.press("j", "j", "k")
    assert menu.highlighted == 1
    accounts.save_active(Account("two@example.com", "gmail"))
    app.push_screen(AccountsScreen())
    await settle(inbox)
    await inbox.press("j")
    assert app.screen.query_one(OptionList).highlighted == 1


async def test_all_keys_are_listed_the_same_way_everywhere(inbox):  # noqa: F811
    app = inbox.app
    app.push_screen(CalendarScreen())
    await settle(inbox)
    await inbox.press("question_mark")
    assert isinstance(app.screen, CheatSheetScreen)


async def test_footers_fit(inbox):  # noqa: F811
    def shown_keys():
        return [b for _, b, *_ in inbox.app.screen.active_bindings.values() if b.show]

    await inbox.pause()
    keys_shown = inbox.app.screen.query("FooterKey")
    assert len(keys_shown) > 8 and max(k.region.right for k in keys_shown) <= 120
    await inbox.press("escape")
    assert [b.description for b in shown_keys()] == ["Search saved mail", "All keys", "Quit"]


def test_accounts_file_is_private():
    accounts.save_active(Account(ME, "gmail", signature="private"))
    assert (config.CONFIG_DIR / accounts.FILE).stat().st_mode & 0o777 == 0o600


# --- speed and odd input ---


async def test_long_list_is_not_drawn_to_be_measured(inbox, monkeypatch):  # noqa: F811
    screen, drawn = inbox.app.screen, []
    from gmail_tui.tui.screens import inbox as module

    draw = module.thread_row
    monkeypatch.setattr(module, "thread_row", lambda *args: drawn.append(1) or draw(*args))
    screen.messages = [
        Summary(i, "A <a@example.com>", ME, f"n {i}", datetime(2026, 1, 1), f"<{i}@y>") for i in range(1, 1001)
    ]
    screen._show_list()
    await inbox.pause()
    assert screen.options.virtual_size.height == 2000
    assert 0 < len(drawn) < 100


@pytest.mark.parametrize("value", [
    "Sam Lee <sam@example.com>", '"Sam Lee" <sam@example.com>', "<sam@example.com>", "sam@example.com",
    '"Lee, Sam" <sam@example.com>', "Sam (home) <sam@example.com>", "=?utf-8?q?J=C3=B6rg?= <j@example.com>",
    "A <a@example.com>, B <b@example.com>", "Sam.J. Lee <sam@example.com>",
])
def test_plain_addresses_read_the_same_as_when_fully_parsed(value):
    msg = email.message_from_string(f"From: {value}\n\n", policy=email.policy.default)
    assert models._header(msg, "From") == str(msg["From"])


def test_sender_without_a_name_shows_something():
    from gmail_tui.tui.screens.inbox import thread_row

    row = thread_row(Thread("x", [Summary(1, "", ME, "hi", datetime.now(), "x")]), False)
    assert "(no sender)" in [str(cell) for cell in row.columns[1].cells]


def test_snippet_for_a_name_that_ends_in_a_comma():
    text = templates.fill("Hi {name}", Account(ME, "gmail"), '"Lee," <lee@example.com>')
    assert text == "Hi Lee,"
