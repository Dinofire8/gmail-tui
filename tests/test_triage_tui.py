from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from test_tui import FakeClient, settle
from textual.widgets import Input, OptionList, Static, TextArea

from gmail_tui import accounts, config, drafts, triage
from gmail_tui.accounts import Account
from gmail_tui.client import Folder, MailError
from gmail_tui.later import BACK, DUE, OWED, REPLIED, SNOOZE, WAITING
from gmail_tui.models import Email, Summary
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.later import ConversationScreen, SnoozedScreen, WaitingScreen
from gmail_tui.tui.screens.sprint import SprintScreen
from gmail_tui.tui.screens.when import WhenScreen

ME = "me@example.com"
START = datetime.now() - timedelta(days=2)


class Client(FakeClient):
    def __init__(self, account, secret=None):
        super().__init__(account, secret)
        self.page = 100
        self.mail = [
            Summary(i, f"Person {i} <p{i}@example.com>", ME, f"[b]Subject {i}[/x]",
                    START + timedelta(minutes=i), f"<{i}@x>")
            for i in range(1, 7)
        ]
        self.sent_mail = []

    def folders(self):
        return [
            Folder("INBOX", "Inbox", "inbox"), Folder("Sent", "Sent", "sent"),
            Folder("Trash", "Trash", "trash"),
        ]

    def folder(self, role):
        return next((f for f in self.folders() if f.role == role), None)

    def list_messages(self, folder, limit, offset=0, query=""):
        mail = {"INBOX": self.mail, "Sent": self.sent_mail}.get(folder, [])
        newest = sorted(mail, key=lambda m: m.date, reverse=True)[:self.page]
        return [replace(m) for m in newest], len(mail) > self.page

    def find_thread(self, folder, key):
        self.calls.append(("find", folder, key))
        mail = {"INBOX": self.mail, "Sent": self.sent_mail}.get(folder, [])
        return [replace(m) for m in mail if m.thread_key == key]

    def read_thread(self, folder, uids, key):
        self.calls.append(("read", uids[0]))
        [email], omitted = super().read_thread(folder, uids, key)
        return [replace(email, sender=f"p{uids[0]}@example.com", to=ME)], omitted

    def set_flag(self, *args):
        if self.fail:
            raise MailError(self.fail)
        super().set_flag(*args)

    def made(self, kind):
        return [call for call in self.calls if call[0] == kind]


class App(GmailApp):
    def make_client(self, account, secret=None):
        return Client(account, secret)


@pytest.fixture
async def inbox(monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 60)
    accounts.save_active(Account(ME, "gmail"))
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("1")
        await settle(pilot)
        assert isinstance(app.screen, MailScreen)
        yield pilot


def shown(screen):
    return [t.latest.uid for t in screen.threads]


def text_of(screen, selector):
    content = screen.query_one(selector, Static).content
    return getattr(content, "plain", str(content))


async def keys(pilot, *names):
    for name in names:
        await pilot.press(name)
        await settle(pilot)


async def sprint(pilot):
    await keys(pilot, "T", "enter")
    assert isinstance(pilot.app.screen, SprintScreen)
    return pilot.app.screen


# --- the list ---


async def test_undo_from_list_never_reaches_the_server(inbox):
    app, screen = inbox.app, inbox.app.screen
    await inbox.press("j", "e", "d")
    await settle(inbox)
    assert shown(screen) == [6, 3, 2, 1] and app.pending == 2
    await keys(inbox, "ctrl+r")
    assert shown(screen) == [6, 3, 2, 1]
    await keys(inbox, "U")
    assert shown(screen) == [6, 4, 3, 2, 1] and screen._highlighted().latest.uid == 4
    await keys(inbox, "U", "U")
    assert shown(screen) == [6, 5, 4, 3, 2, 1]
    assert app.pending == 0 and not app.client.made("move")


async def test_undo_after_sending_says_so(inbox, monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 0.05)
    app, screen = inbox.app, inbox.app.screen
    await keys(inbox, "e", "U")
    assert app.client.made("move") == [("move", "INBOX", [6], "archive")]
    assert shown(screen) == [5, 4, 3, 2, 1] and app.pending == 0
    assert any("Too late" in n.message for n in app._notifications)


async def test_failed_move_comes_back(inbox):
    app, screen = inbox.app, inbox.app.screen
    app.client.fail = "offline"
    await keys(inbox, "space", "space", "e")
    assert shown(screen) == [4, 3, 2, 1]
    app.changes.flush()
    await settle(inbox)
    assert shown(screen) == [6, 5, 4, 3, 2, 1] and app.pending == 0
    assert sum(n.message == "offline" for n in app._notifications) == 1


async def test_reopening_the_inbox_hides_held_moves(inbox):
    await keys(inbox, "e", "escape", "1")
    assert shown(inbox.app.screen) == [5, 4, 3, 2, 1]


async def test_quit_sends_held_moves(inbox):
    app = inbox.app
    await inbox.press("e", "d", "ctrl+q")
    await inbox.pause(0.4)
    assert [call[2:] for call in app.client.made("move")] == [([6], "archive"), ([5], "trash")]


async def test_quit_keeps_the_draft_and_sends_held_moves(inbox):
    app = inbox.app
    await keys(inbox, "e", "c")
    await keys(inbox, "x", "ctrl+q")
    await inbox.pause(0.4)
    assert [saved.draft.to for saved in drafts.saved_messages()] == ["x"]
    assert [call[2:] for call in app.client.made("move")] == [([6], "archive")]


async def test_marking_and_batches(inbox, monkeypatch):
    app, screen = inbox.app, inbox.app.screen
    await keys(inbox, "space", "space", "k", "space")
    assert screen.marked == {"<6@x>"}
    await keys(inbox, "space", "s")
    assert [call[2] for call in app.client.made("flag")] == [[6], [4]] and not screen.marked
    await keys(inbox, "space", "escape")
    assert not screen.marked and app.screen is screen
    monkeypatch.setattr("gmail_tui.tui.screens.inbox.BIG_BATCH", 2)
    await keys(inbox, "home", "space", "space", "space", "d")
    assert isinstance(app.screen, Confirm)
    await keys(inbox, "escape")
    assert len(screen.marked) == 3 and len(shown(screen)) == 6
    await keys(inbox, "d")
    await inbox.click("#confirm")
    await settle(inbox)
    assert shown(screen) == [3, 2, 1]
    await keys(inbox, "U")
    assert len(shown(screen)) == 6


async def test_lanes(inbox):
    app, screen = inbox.app, inbox.app.screen
    app.client.mail[5].list_unsubscribe = "<https://example.com>"
    app.client.mail[4].sender = "no-reply@example.com"
    await keys(inbox, "ctrl+r", "L")
    assert shown(screen) == [4, 3, 2, 1, 6, 5]
    options = screen.query_one("#thread-list", OptionList)
    assert options.option_count == 9 and config.load_config()[0]["inbox"]["lanes"]
    await keys(inbox, "end")
    assert screen._highlighted().latest.uid == 5
    await keys(inbox, "e")
    assert shown(screen) == [4, 3, 2, 1, 6] and screen._highlighted().latest.uid == 6
    await keys(inbox, "L")
    assert shown(screen) == [6, 4, 3, 2, 1]


# --- snooze ---


def wake(app, state="", until=1.0):
    """Pretend every snooze or reminder is due."""
    for item in list(app.later.items):
        app.later.put(replace(item, until=until, state=state))


async def test_snooze_preview_and_undo(inbox):
    app, screen = inbox.app, inbox.app.screen
    await keys(inbox, "z")
    assert isinstance(app.screen, WhenScreen)
    await keys(inbox, *"zz")
    assert "Try" in text_of(app.screen, "#when-preview")
    await keys(inbox, "enter")
    assert isinstance(app.screen, WhenScreen)
    app.screen.query_one("#when", Input).value = "2h"
    await settle(inbox)
    assert "in 2 hours" in text_of(app.screen, "#when-preview")
    await keys(inbox, "enter")
    assert shown(screen) == [5, 4, 3, 2, 1] and "1 snoozed" in str(screen.query_one("#list-panel").border_title)
    await keys(inbox, "U")
    assert len(shown(screen)) == 6 and not app.later.items
    assert not app.client.made("move")


async def test_snooze_survives_restart_and_returns_to_the_top(inbox):
    app = inbox.app
    await keys(inbox, "end", "z", "down", "enter")
    assert shown(app.screen) == [6, 5, 4, 3, 2]
    await keys(inbox, "escape", "1")
    screen = app.screen
    assert shown(screen) == [6, 5, 4, 3, 2]
    app.client.page = 3  # so it's too old to be in the loaded page
    wake(app)
    await keys(inbox, "ctrl+r")
    assert shown(screen) == [1, 6, 5, 4]
    assert app.later.items[0].state == BACK
    await keys(inbox, "home", "e")
    assert shown(screen) == [6, 5, 4] and not app.later.items
    await keys(inbox, "U")
    assert shown(screen)[0] == 1 and app.later.items[0].state == BACK
    await keys(inbox, "home", "enter", "escape")
    assert shown(screen)[0] == 1
    await keys(inbox, "escape", "1")
    assert shown(app.screen) == [6, 5, 4] and not app.later.items


async def test_new_message_ends_a_snooze(inbox):
    app, screen = inbox.app, inbox.app.screen
    await keys(inbox, "z", "enter")
    app.client.mail.append(replace(app.client.mail[5], uid=9, date=datetime.now()))
    await keys(inbox, "ctrl+r")
    assert shown(screen)[0] == 9 and app.later.items[0].state == BACK


async def test_snoozed_mail_that_was_archived_elsewhere(inbox):
    app, screen = inbox.app, inbox.app.screen
    await keys(inbox, "z", "enter")
    app.client.mail.pop()
    wake(app)
    await keys(inbox, "ctrl+r")
    assert not app.later.items and shown(screen) == [5, 4, 3, 2, 1]


async def test_snoozed_list(inbox):
    app = inbox.app
    await keys(inbox, "z", "enter", "Z")
    assert isinstance(app.screen, SnoozedScreen)
    await keys(inbox, "enter")
    assert isinstance(app.screen, ConversationScreen)
    assert "[/red]" in text_of(app.screen, "#conversation-text")
    assert not app.client.made("flag")
    await keys(inbox, "escape", "x", "escape")
    assert isinstance(app.screen, MailScreen) and len(shown(app.screen)) == 6


# --- waiting ---


async def test_reminder_when_no_reply_comes(inbox):
    app, screen = inbox.app, inbox.app.screen
    question = Summary(50, ME, "Ann <ann@example.com>", "Question", START, "<q@x>")
    app.client.sent_mail = [question]
    await keys(inbox, "g", "j", "enter", "w", "enter")
    assert app.later.all(ME, WAITING)[0].who == "Ann"
    wake(app)
    screen._look_after()
    await settle(inbox)
    assert app.later.items[0].state == DUE
    assert any("Ann: Question" in n.message for n in app._notifications)
    app.client.mail.append(replace(question, uid=60, sender="Ann <ann@example.com>", date=datetime.now()))
    await keys(inbox, "W")
    assert isinstance(app.screen, WaitingScreen) and app.later.items[0].state == REPLIED
    await keys(inbox, "enter")
    assert isinstance(app.screen, ConversationScreen) and not app.later.items


async def test_nudge(inbox):
    app = inbox.app
    await keys(inbox, "w", "enter", "W", "n")
    assert isinstance(app.screen, ComposeScreen)
    assert "Just checking in" in app.screen.query_one(TextArea).text


# --- sprint ---


async def test_sprint_decides_undoes_and_sums_up(inbox):
    app, mail = inbox.app, inbox.app.screen
    screen = await sprint(inbox)
    await keys(inbox, "e", "d", "s", "r", "space")
    assert not app.client.made("move") and not app.client.made("flag")
    assert shown(mail) == [4, 3, 2, 1] and mail.threads[0].starred
    assert app.later.all(ME, OWED)[0].key == "<3@x>"
    await keys(inbox, "u", "u", "u", "u")
    assert screen.position == 1 and shown(mail) == [5, 4, 3, 2, 1]
    assert not mail.threads[1].starred and not app.later.items
    await keys(inbox, "d", "space", "space", "z", "enter", "space")
    assert screen.finished
    summary = text_of(screen, "#summary-text")
    assert "3 cleared" in summary and "1 day in a row" in summary
    await keys(inbox, "u")
    assert not screen.finished and screen.position == 5
    await keys(inbox, "e", "enter")
    assert app.screen is mail and shown(mail) == [4, 3]
    assert [call[2:] for call in app.client.made("move")] == [
        ([6], "archive"), ([5], "trash"), ([1], "archive"),
    ]
    assert app.pending == 0 and sum(triage.load_days().values()) == 6


async def test_sprint_preloads(inbox):
    app = inbox.app
    screen = await sprint(inbox)
    assert [call[1] for call in app.client.made("read")] == [6, 5, 4]
    await inbox.press("space")
    assert "[/red]" in text_of(screen, "#sprint-text")
    await keys(inbox, "o")
    assert isinstance(app.screen, ConversationScreen)
    await keys(inbox, "escape")
    assert app.screen is screen and screen.position == 1


async def test_sprint_sends_old_decisions_and_undo_admits_it(inbox, monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.screens.sprint.UNDO_LEVELS", 1)
    app = inbox.app
    screen = await sprint(inbox)
    await keys(inbox, "e", "e", "u")
    assert [call[2] for call in app.client.made("move")] == [[6]] and screen.position == 1
    await keys(inbox, "u")
    assert screen.position == 1


async def test_sprint_timer_and_marks(inbox):
    app = inbox.app
    await keys(inbox, "space", "space", "space", "T", "j", "enter")
    screen = app.screen
    assert screen.limit == 300 and len(screen.cards) == 3
    screen.started -= 301
    await keys(inbox, "e")
    assert screen.finished and "1 cleared" in text_of(screen, "#summary-text")


async def test_quitting_mid_sprint_keeps_the_decisions(inbox):
    app = inbox.app
    await sprint(inbox)
    await inbox.press("e", "d", "ctrl+q")
    await inbox.pause(0.4)
    assert len(app.client.made("move")) == 2
    assert not app.is_running or app.pending == 0


async def test_sprint_answers_what_was_put_aside(inbox):
    app = inbox.app
    screen = await sprint(inbox)
    await keys(inbox, "r", "escape", "a")
    assert isinstance(app.screen, ComposeScreen)
    await keys(inbox, "escape")
    assert app.screen is screen
    await keys(inbox, "enter", "W")
    assert isinstance(app.screen, WaitingScreen) and app.later.all(ME, OWED)


async def test_empty_inbox(inbox):
    app = inbox.app
    app.client.mail = []
    await keys(inbox, "ctrl+r", "T", "z", "w", "space", "U", "e")
    assert isinstance(app.screen, MailScreen)
