import threading
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from textual.widgets import Button, Input, OptionList, Select, Static, TextArea

from gmail_tui import accents, accounts, drafts, people, unified, unsubscribe
from gmail_tui.accounts import Account
from gmail_tui.client import Folder, MailError
from gmail_tui.later import BACK, OWED, SNOOZE, WAITING
from gmail_tui.models import Email, Summary
from gmail_tui.offline import CachedClient
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.all_inboxes import AllInboxesScreen
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Pick
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.later import SnoozedScreen, WaitingScreen
from gmail_tui.tui.screens.search import ResultScreen, SearchScreen
from gmail_tui.tui.screens.settings import SettingsScreen
from gmail_tui.tui.screens.sprint import SprintScreen
from gmail_tui.tui.switching import Switcher

ANN, BO = "ann@example.com", "bo@example.net"
START = datetime.now().replace(microsecond=0) - timedelta(days=2)
INVITE = """BEGIN:VCALENDAR
VERSION:2.0
METHOD:REQUEST
BEGIN:VEVENT
UID:meeting@example.org
DTSTART:20990105T100000Z
DTEND:20990105T110000Z
SUMMARY:Planning
ORGANIZER:mailto:sam@example.org
ATTENDEE:mailto:{}
END:VEVENT
END:VCALENDAR
"""


class Server:
    """One account's server. Both have the same UIDs, Message-IDs, senders and subjects."""

    def __init__(self, account, minutes):
        self.account, self.inbox = account, "INBOX" if account.email == ANN else "Inbox"
        self.calls, self.sent, self.error = [], [], None
        self.gate = threading.Event()
        self.gate.set()
        self.mail = [
            Summary(uid, "Sam <sam@example.org>", account.email, f"Subject {uid}",
                    START + timedelta(hours=uid, minutes=minutes), f"<{uid}@example.org>",
                    unread=True, list_unsubscribe="<mailto:leave@example.org>")
            for uid in (1, 2, 3)
        ]

    def _reached(self, *call):
        self.gate.wait(10)
        if self.error:
            raise self.error
        self.calls.append(call)

    def made(self, kind):
        return [call[1:] for call in self.calls if call[0] == kind]

    def check(self):
        self._reached("check")

    def folders(self):
        return [Folder(self.inbox, "Inbox", "inbox"), Folder("Sent", "Sent", "sent"),
                Folder("Trash", "Trash", "trash"), Folder("Archive", "Archive", "archive")]

    def folder(self, role):
        return next((f for f in self.folders() if f.role == role), None)

    def validity(self, folder):
        return "7"

    def expect_validity(self, folder, validity):
        pass

    def _at(self, folder, uids, key):
        assert folder == self.inbox
        found = [m for m in self.mail if m.uid in uids]
        assert [m.uid for m in found] == uids and {m.thread_key for m in found} == {key}
        return found

    def list_messages(self, folder, limit, offset=0, query=""):
        self._reached("list", folder, query)
        newest = sorted(self.mail, key=lambda m: m.date, reverse=True) if folder == self.inbox else []
        return [replace(m) for m in newest[offset:offset + limit]], len(newest) > offset + limit

    def unread_count(self, folder):
        self._reached("count", folder)
        return sum(m.unread for m in self.mail)

    def find_thread(self, folder, key):
        self._reached("find", folder, key)
        return [replace(m) for m in self.mail if m.thread_key == key] if folder == self.inbox else []

    def thread_size(self, *args):
        return 10

    def read_thread(self, folder, uids, key):
        self._reached("read", folder, uids, key)
        self._at(folder, uids, key)
        me = self.account.email
        return [Email(uids[0], f"Subject {uids[0]}", "Sam <sam@example.org>", me, message_id=key,
                      body=f"for {me}", calendars=[INVITE.format(me)])], 0

    def header(self, folder, uid, name):
        self._reached("header", folder, uid)
        return ""

    def set_flag(self, folder, uids, key, flag, on):
        self._reached("flag", folder, uids, key, flag, on)
        for m in self._at(folder, uids, key):
            setattr(m, "unread" if flag == "\\Seen" else "starred", on != (flag == "\\Seen"))

    def move(self, folder, uids, key, role):
        self._reached("move", folder, uids, key, role)
        gone = self._at(folder, uids, key)
        self.mail = [m for m in self.mail if m not in gone]

    def send(self, message):
        self._reached("send")
        self.sent.append(message)

    def save_sent(self, message):
        self.calls.append(("saved", message["From"]))


class App(GmailApp):
    def __init__(self):
        super().__init__()
        self.servers = {}

    def make_client(self, account, secret=None):
        server = Server(account, 30 if account.email == BO else 0)
        self.servers[account.email] = server
        return CachedClient(server, self._mail_store(account), False)


async def settle(pilot, rounds=5):
    for _ in range(rounds):
        await pilot.pause(0.03)


async def keys(pilot, *names):
    for name in names:
        await pilot.press(name)
        await settle(pilot)


@pytest.fixture
async def home(monkeypatch):
    monkeypatch.setattr(unified, "PATIENCE", 5)  # so a busy computer doesn't change the order
    accounts.save_active(Account(BO, "yahoo", name="Bo", signature="Bo at work"))
    accounts.save_active(Account(ANN, "gmail", name="Ann", signature="Ann"))
    app = App()
    app.cfg["compose"]["undo_seconds"] = 0
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        yield pilot


@pytest.fixture
async def everything(home):
    await keys(home, "0")
    assert isinstance(home.app.screen, AllInboxesScreen)
    yield home


def shown(screen):
    """Each row as the account's initial and the UID there."""
    sources = map(screen.source_of, screen.threads)
    return " ".join(f"{s.email[0]}{s.thread.latest.uid}" for s in sources)


def border(screen):
    return str(screen.query_one("#list-panel").border_title)


# --- the list ---


async def test_both_accounts_by_date(everything):
    app, screen = everything.app, everything.app.screen
    assert shown(screen) == "b3 a3 b2 a2 b1 a1"
    assert border(screen) == "All inboxes · 6 unread"
    assert ANN in screen.sub_title and BO in screen.sub_title
    assert app.account.email == ANN


async def test_every_change_goes_to_its_own_account(everything):
    app, screen = everything.app, everything.app.screen
    ann, bo = app.servers[ANN], app.servers[BO]
    await keys(everything, "e", "j", "d", "s", "u")
    # b3 archived; a3 skipped; b2 trashed; a2 starred and read
    assert bo.made("move") == [("Inbox", [3], "<3@example.org>", "archive"),
                               ("Inbox", [2], "<2@example.org>", "trash")]
    assert ann.made("move") == [] and bo.made("flag") == []
    assert ann.made("flag") == [("INBOX", [2], "<2@example.org>", "\\Flagged", True),
                                ("INBOX", [2], "<2@example.org>", "\\Seen", True)]
    assert shown(screen) == "a3 a2 b1 a1"
    await keys(everything, "ctrl+r")
    assert shown(screen) == "a3 a2 b1 a1"
    assert [t.starred for t in screen.threads] == [False, True, False, False]
    assert [t.unread for t in screen.threads] == [True, False, True, True]


async def test_marks_undo_and_failure(everything, monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 60)
    app, screen = everything.app, everything.app.screen
    ann, bo = app.servers[ANN], app.servers[BO]
    await keys(everything, "space", "space", "e")
    assert shown(screen) == "b2 a2 b1 a1"
    # Neither account's own list shows mail that is about to leave.
    await keys(everything, "escape", "1")
    assert shown(app.screen) == "a2 a1"
    await keys(everything, "escape", "0")
    screen = app.screen
    assert shown(screen) == "b2 a2 b1 a1"
    await keys(everything, "d", "U")
    assert shown(screen) == "b2 a2 b1 a1"
    ann.error = MailError("no")
    app.changes.flush()
    await settle(everything, 10)
    assert bo.made("move") == [("Inbox", [3], "<3@example.org>", "archive")]
    # The screen that archived it is gone, so this one has to show it again.
    assert "A can't load" in border(screen)
    assert shown(screen) == "b2 a2 b1 a1"
    ann.error = None
    await keys(everything, "ctrl+r")
    assert shown(screen) == "a3 b2 a2 b1 a1" and "can't" not in border(screen)


async def test_failed_move_comes_back(everything):
    screen, bo = everything.app.screen, everything.app.servers[BO]
    bo.error = MailError("no")
    await keys(everything, "e")
    await settle(everything)
    assert shown(screen) == "b3 a3 b2 a2 b1 a1"


async def test_failed_move_that_comes_back_isnt_new_mail(everything, monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 60)
    app = everything.app
    await keys(everything, "e", "escape", "0")
    assert shown(app.screen) == "a3 b2 a2 b1 a1"
    app.servers[BO].move = lambda *args: (_ for _ in ()).throw(MailError("no"))
    app.changes.flush()
    await settle(everything)
    assert shown(app.screen) == "b3 a3 b2 a2 b1 a1"
    assert not any(n.title == "New mail" for n in app._notifications)


async def test_one_failing_account_doesnt_stop_the_other(home):
    app = home.app
    app.servers[ANN].error = OSError("down")
    await keys(home, "0")
    assert shown(app.screen) == "b3 b2 b1"
    assert border(app.screen) == "All inboxes · 3 unread · A offline"
    await keys(home, "d")
    assert app.servers[BO].made("move")
    app.servers[ANN].error = None
    await keys(home, "ctrl+r")
    assert shown(app.screen) == "a3 b2 a2 b1 a1"


async def test_slow_account_joins_later(home, monkeypatch):
    monkeypatch.setattr(unified, "PATIENCE", 0.2)
    app = home.app
    app.servers[ANN].gate.clear()
    await keys(home, "0")
    await settle(home, 12)
    assert shown(app.screen) == "b3 b2 b1" and "A still loading" in border(app.screen)
    # The other account isn't held up, and a change there survives the late answer.
    await keys(home, "e", "s")
    assert len(app.servers[BO].made("move")) == len(app.servers[BO].made("flag")) == 1
    app.servers[ANN].gate.set()
    await settle(home, 30)
    assert shown(app.screen) == "a3 b2 a2 b1 a1" and "loading" not in border(app.screen)
    assert [t.starred for t in app.screen.threads] == [False, True, False, False, False]


async def test_new_mail_is_judged_by_account(everything):
    app, screen = everything.app, everything.app.screen
    ann = app.servers[ANN]
    told = []
    app.notify = lambda text, **options: told.append(text)
    screen.notify = lambda text, **options: told.append(text)
    screen._refresh_quietly()
    await settle(everything)
    assert told == []
    ann.mail.append(replace(ann.mail[0], uid=4, sender="Cy <cy@example.org>", thread_key="<4@x>",
                            date=datetime.now()))
    screen._refresh_quietly()
    await settle(everything)
    assert told == ["Cy"] and shown(screen).startswith("a4 b3")


async def test_load_more_and_search(everything):
    app, screen = everything.app, everything.app.screen
    app.cfg["inbox"]["max_results"] = 2
    screen._reset_list()
    await settle(everything)
    assert shown(screen) == "b3 a3" and screen.has_more
    await keys(everything, "m")
    assert shown(screen) == "b3 a3 b2 a2"
    await keys(everything, "slash", *"hi", "enter")
    assert app.servers[ANN].made("list")[-1] == ("INBOX", "hi")
    assert app.servers[BO].made("list")[-1] == ("Inbox", "hi")


# --- reading and writing ---


@pytest.mark.parametrize("steps, email, signature", [(0, BO, "Bo at work"), (1, ANN, "Ann")])
async def test_reply_comes_from_the_account_that_got_it(everything, steps, email, signature):
    app = everything.app
    other = ANN if email == BO else BO
    await keys(everything, *["j"] * steps, "enter")
    assert f"for {email}" in app.screen.query_one("#message", Static).content.plain
    assert email in str(app.screen.query_one("#reader").border_subtitle)
    assert app.servers[email].made("flag") and not app.servers[other].made("flag")
    for key in ("r", "a", "f"):
        await keys(everything, key)
        assert isinstance(app.screen, ComposeScreen)
        assert app.screen.query_one("#from", Select).value == email
        assert f"-- \n{signature}\n" in app.screen.query_one(TextArea).text
        await keys(everything, "escape")
    await keys(everything, "r", "h", "i", "ctrl+s")
    if not isinstance(app.screen, AllInboxesScreen):
        app.screen.query_one("#send", Button).press()
    await settle(everything, 15)
    [message] = app.servers[email].sent
    assert email in message["From"] and message["To"] == "Sam <sam@example.org>"
    assert app.servers[other].sent == [] and app.account.email == ANN


async def test_forward_and_invitation_and_unsubscribe(everything):
    app = everything.app
    ann, bo = app.servers[ANN], app.servers[BO]
    await keys(everything, "enter", "I")
    assert app.screen.account.email == BO
    app.screen.query_one("#accept", Button).press()
    await settle(everything, 10)
    assert BO in bo.sent[0]["From"] and not ann.sent
    await keys(everything, "x")
    app.screen.query_one("#confirm", Button).press()
    await settle(everything, 10)
    assert len(bo.sent) == 2 and bo.sent[1]["To"] == "leave@example.org" and not ann.sent
    assert "sam@example.org" in unsubscribe.load_history(BO)
    assert not unsubscribe.load_history(ANN)


async def test_person_card_belongs_to_the_account(everything):
    app = everything.app
    await keys(everything, "p")
    card = app.screen
    assert card.account.email == BO and len(card.seen) == 3
    await keys(everything, "n")
    app.screen.query_one("#nickname", Input).value = "Sammy"
    await keys(everything, "ctrl+s")
    assert people.load_notes(BO) and not people.load_notes(ANN)
    await keys(everything, "c")
    assert app.screen.account.email == BO


async def test_changing_who_its_from(home):
    app = home.app
    await keys(home, "3")
    screen = app.screen
    picker, body = screen.query_one("#from", Select), screen.query_one(TextArea)
    assert picker.value == ANN and body.text == "\n\n-- \nAnn\n"
    picker.value = BO
    await settle(home)
    assert body.text == "\n\n-- \nBo at work\n" and BO in screen.title
    assert not screen.edited  # nothing to keep yet
    body.focus()
    body.move_cursor((0, 0))
    await keys(home, *"dear")
    picker.value = ANN
    await settle(home)
    assert body.text == "dear\n\n-- \nAnn\n" and body.cursor_location == (0, 4)
    await screen.keep()
    picker.value = BO
    await settle(home)
    await screen.keep()
    assert [s.account for s in drafts.drafts()] == [BO]
    body.text = "all gone"
    picker.value = ANN
    await settle(home)
    assert body.text == "all gone"
    screen.query_one("#to", Input).value = "sam@example.org"
    screen.query_one("#subject", Input).value = "Hi"
    await keys(home, "ctrl+s")
    await settle(home, 15)
    assert len(app.servers[ANN].sent) == 1 and ANN in app.servers[ANN].sent[0]["From"]
    assert BO not in app.servers or not app.servers[BO].sent


# --- later and sprint ---


async def test_snooze_hides_only_that_accounts_copy(everything):
    app, screen = everything.app, everything.app.screen
    await keys(everything, "j", "z", "enter")
    assert [i.account for i in app.later.items] == [ANN]
    assert shown(screen) == "b3 b2 a2 b1 a1"
    await keys(everything, "Z")
    assert isinstance(app.screen, SnoozedScreen) and len([i for i in app.screen.rows if i]) == 1
    await keys(everything, "escape", "U")
    assert shown(screen) == "b3 a3 b2 a2 b1 a1" and app.later.items == []


async def test_snoozed_mail_that_isnt_loaded_comes_back(everything):
    app, screen = everything.app, everything.app.screen
    await keys(everything, *["j"] * 4, "z", "enter")
    [item] = app.later.items
    assert item.account == BO and item.key == "<1@example.org>"
    screen.messages = screen.messages[:2]
    app.later.put(replace(item, until=1.0))
    screen._look_after()
    await settle(everything)
    assert shown(screen) == "b1 b3 a3"
    assert app.servers[BO].made("find") and not app.servers[ANN].made("find")
    assert app.later.all(BO, SNOOZE)[0].state == BACK
    await keys(everything, "home", "e")
    assert app.servers[BO].made("move") == [("Inbox", [1], "<1@example.org>", "archive")]
    assert app.later.items == []


async def test_waiting_list_covers_every_account(everything):
    app = everything.app
    await keys(everything, "space", "space", "w", "enter")
    assert sorted(i.account for i in app.later.items if i.kind == WAITING) == [ANN, BO]
    await keys(everything, "W")
    assert isinstance(app.screen, WaitingScreen)
    rows = [i for i in app.screen.rows if i]
    app.screen.query_one(OptionList).highlighted = app.screen.rows.index(rows[-1])
    await keys(everything, "n")
    assert isinstance(app.screen, ComposeScreen) and app.screen.account.email == rows[-1].account


async def test_sprint_decides_in_the_right_account(everything):
    app = everything.app
    ann, bo = app.servers[ANN], app.servers[BO]
    await keys(everything, "T", "enter")
    assert isinstance(app.screen, SprintScreen)
    await keys(everything, "e", "d", "s", "s", "u", "r", "r", "escape")
    # b3 archived, a3 trashed, b2 starred, a2 star undone and owed, b1 owed
    assert [(i.account, i.key) for i in app.later.items if i.kind == OWED] == [
        (ANN, "<2@example.org>"), (BO, "<1@example.org>")]
    await keys(everything, "a")
    assert app.screen.account.email == ANN
    await keys(everything, "escape")
    assert app.screen.account.email == BO
    await keys(everything, "escape", "enter")
    await settle(everything)
    assert ann.made("move") == [("INBOX", [3], "<3@example.org>", "trash")]
    assert bo.made("move") == [("Inbox", [3], "<3@example.org>", "archive")]
    assert bo.made("flag") == [("Inbox", [2], "<2@example.org>", "\\Flagged", True)]
    assert ann.made("flag") == []


# --- getting around ---


async def test_switcher(everything):
    app = everything.app
    app.servers[ANN].error = OSError("down")
    await keys(everything, "grave_accent")
    switcher = app.screen
    assert isinstance(switcher, Switcher) and switcher.places == ["*", ANN, BO]
    assert switcher.unread == {ANN: 3, BO: 3} and switcher.notes == {ANN: "offline"}
    assert switcher.query_one(OptionList).highlighted == 0
    await keys(everything, "grave_accent", "grave_accent", "enter")
    assert type(app.screen) is MailScreen and app.account.email == BO
    assert shown(app.screen) == "b3 b2 b1" and app.screen.title == BO
    assert accounts.load_accounts()[0].email == BO
    await keys(everything, "grave_accent", "escape")
    assert app.account.email == BO
    await keys(everything, "grave_accent", "0")
    assert isinstance(app.screen, AllInboxesScreen)
    assert [type(s) for s in app.screen_stack[1:]] == [HomeScreen, AllInboxesScreen]
    assert len(app.servers) == 2  # nobody had to sign in again


async def test_folders_of_every_account(everything):
    app = everything.app
    await keys(everything, "g")
    assert isinstance(app.screen, Pick)
    index = next(i for i, text in enumerate(app.screen.items) if "Sent" in text and BO in text)
    app.screen.query_one(OptionList).highlighted = index
    await keys(everything, "enter")
    assert type(app.screen) is MailScreen and app.screen.folder.role == "sent"
    assert app.screen.client.account.email == app.account.email == BO


async def test_searching_saved_mail_everywhere(everything):
    app = everything.app
    await keys(everything, "ctrl+f", *"subject:2")
    await settle(everything)
    assert isinstance(app.screen, SearchScreen)
    hits = [e for e in app.screen.entries if hasattr(e, "summary")]
    assert len(hits) == 2
    await keys(everything, "enter")
    assert isinstance(app.screen, ResultScreen) and app.screen.client.account.email == BO
    await keys(everything, "d")
    assert app.servers[BO].made("move") == [("Inbox", [2], "<2@example.org>", "trash")]
    assert app.servers[ANN].made("move") == []


async def test_settings_choose_a_color(home):
    app = home.app
    await keys(home, "5")
    assert isinstance(app.screen, SettingsScreen)
    app.screen.query_one("#accent-1", Select).value = accents.PALETTE["Red"]
    await settle(home)
    await keys(home, "ctrl+s")
    assert accents.load() == {BO: accents.PALETTE["Red"]}
    await keys(home, "0")
    assert app.screen.badges[BO].color == accents.PALETTE["Red"]


# --- checking the other accounts ---


async def test_new_mail_in_other_accounts(home):
    app, watch, told = home.app, home.app.mail_watch, []
    app.notify = lambda text, title="", **options: told.append((title, text))
    await watch.check_others()
    assert watch.unread == {BO: 3} and told == []
    assert not app.servers[ANN].made("list")
    bo = app.servers[BO]
    bo.mail.append(replace(bo.mail[0], uid=9, sender="Cy <cy@example.org>", thread_key="<9@x>",
                           date=datetime.now()))
    await watch.check_others()
    await watch.check_others()
    assert told == [(f"New mail in {BO}", "Cy")] and watch.unread == {BO: 4}
    bo.error = OSError("down")
    await watch.check_others()
    bo.error = None
    # The combined inbox does its own checking, and what it showed isn't new later.
    bo.mail.append(replace(bo.mail[0], uid=10, thread_key="<10@x>", date=datetime.now()))
    await keys(home, "0")
    calls = len(bo.calls)
    await watch.check_others()
    assert len(bo.calls) == calls
    await keys(home, "escape")
    await watch.check_others()
    assert len(told) == 1


async def test_checks_follow_the_refresh_setting(home, monkeypatch):
    app, watch = home.app, home.app.mail_watch
    checks = []

    async def check():
        checks.append(1)

    monkeypatch.setattr(watch, "check_others", check)
    app.cfg["inbox"]["refresh_seconds"] = 0
    watch.tick()
    app.cfg["inbox"]["refresh_seconds"] = 30
    watch.tick()
    watch.tick()
    await settle(home)
    assert checks == [1]


# --- one account ---


async def test_one_account_has_none_of_this():
    accounts.save_active(Account(ANN, "gmail", signature="Ann"))
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        home = app.screen
        assert "all" not in [o.id for o in home.query_one("#menu", OptionList).options]
        await keys(pilot, "0", "grave_accent")
        assert app.screen is home and "switch" not in str(home.query_one("#home-account", Static).content)
        assert "grave_accent" not in home.active_bindings and "0" not in home.active_bindings
        app.mail_watch.tick()
        assert app.mail_watch.looked_around < 0
        await keys(pilot, "3")
        assert not app.screen.query("#from")
        await keys(pilot, "escape", "5")
        assert not app.screen.query("AccountColors")
        await keys(pilot, "escape", "1", "grave_accent")
        assert type(app.screen) is MailScreen and shown(app.screen) == "a3 a2 a1"
        assert app.screen._drawing(app.screen.threads[0])().columns[0].width == 1
        assert border(app.screen) == "Inbox · 3 unread"
        accounts.save_active(Account(BO, "yahoo"))
        await keys(pilot, "escape")
        app.use_account(accounts.load_accounts()[0])
        await keys(pilot, "1", "escape")
        assert "all" in [o.id for o in home.query_one("#menu", OptionList).options]
        await keys(pilot, "4")
        app.screen.query_one(OptionList).highlighted = 1
        await keys(pilot, "d")
        app.screen.query_one("#confirm", Button).press()
        await settle(pilot)
        await keys(pilot, "escape")
        assert "all" not in [o.id for o in home.query_one("#menu", OptionList).options]


# --- with Autopilot, the Daily Edition, notifications and the demo ---


async def test_desktop_notifications_name_mail_once(everything, monkeypatch):
    app, watch = everything.app, everything.app.mail_watch
    app.cfg["notifications"] = {"desktop": "subject", "quiet_hours": ""}
    # Lower than any UID in the other account, and equal to one here.
    for server, uid in ((app.servers[ANN], 4), (app.servers[BO], 4)):
        server.mail.append(replace(server.mail[0], uid=uid, subject=f"to {server.account.email}",
                                   thread_key="<4@x>", date=datetime.now()))
    app.screen._refresh_quietly()
    await settle(everything)
    assert sorted(m.subject for m in watch.waiting) == [f"to {ANN}", f"to {BO}"]
    await keys(everything, "escape")
    await watch.check_others()
    watch.looked = datetime.min
    watch.looked_around = -float("inf")
    watch.tick()
    await settle(everything)
    await keys(everything, "1")
    assert len(watch.waiting) == 2


async def test_rules_and_the_edition_get_one_account():
    from gmail_tui.demo.sandbox import sandbox
    from gmail_tui.demo.app import MAIN, SIDE, DemoApp
    from gmail_tui.tui.screens.autopilot import AutopilotScreen
    from gmail_tui.tui.screens.edition import Card, EditionScreen, StoryScreen

    with sandbox() as opened:
        app = DemoApp(opened)
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            await keys(pilot, "0")
            screen = app.screen
            assert isinstance(screen, AllInboxesScreen)
            assert {screen.source_of(t).email for t in screen.threads} == {MAIN.email, SIDE.email}
            assert app.pilot.mail.client is app.client and app.client.account.email == MAIN.email
            await app.pilot.run()
            assert not app.pilot.errors
            await keys(pilot, "grave_accent")
            await settle(pilot)
            assert app.screen.notes == {} and set(app.screen.unread) == {MAIN.email, SIDE.email}
            await keys(pilot, "escape", "A")
            assert isinstance(app.screen, AutopilotScreen)
            await keys(pilot, "escape", "B")
            assert isinstance(app.screen, EditionScreen)
            for _ in range(40):
                if app.screen.query(Card):
                    break
                await pilot.pause(0.1)
            story = next(c for c in app.screen.query(Card) if hasattr(c.item, "uids"))
            app.screen.post_message(Card.Opened(story.item))
            await settle(pilot, 10)
            assert isinstance(app.screen, StoryScreen) and app.screen.client is app.client
            assert app.screen.emails


async def test_palette_offers_all_inboxes_only_with_several(home):
    from gmail_tui.tui.palette import Commands

    app = home.app
    await keys(home, "1")
    names = [c.name for c in Commands(app.screen)._places()]
    assert "Go to All inboxes" in names
    app.several = False
    assert "Go to All inboxes" not in [c.name for c in Commands(app.screen)._places()]
