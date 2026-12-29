import time
from datetime import datetime, timedelta

import pytest
from textual.widgets import Checkbox, Input, Select, Static

from gmail_tui import accounts, autopilot, insights, people
from gmail_tui.accounts import Account
from gmail_tui.autopilot import Rule
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.autopilot import ACTIVITY, IDEAS, AutopilotScreen
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.rule_editor import RuleEditor

from fake_imap import Server, ServerClient
from fake_mailbox import Mailbox, scan

ME = "me@example.com"
SHOP = '"Shop [x]" <deals@shop.example.com>'


class App(GmailApp):
    server: Server

    def make_client(self, account, secret=None):
        return ServerClient(account, self.server)


def stock(server):
    now = datetime.now()
    for day in range(12, 2, -1):
        server.add(SHOP, f"[bold]Sale {day}[/nope]", date=now - timedelta(days=day),
                   List_Id="<deals.example.com>")
    server.add("Ann Lee <ann@example.org>", "Lunch?", date=now - timedelta(days=2))
    server.add(SHOP, "Best sale", date=now - timedelta(days=9), flags=["\\Flagged"],
               List_Id="<deals.example.com>")


@pytest.fixture
async def pilot():
    accounts.save_active(Account(ME, "yahoo"))
    people.save_note(ME, "ann@example.org", "boss", "")
    app = App()
    app.server = Server()
    stock(app.server)
    async with app.run_test(size=(120, 45)) as pilot:
        app.pilot.due = float("inf")  # the tests decide when rules run
        app.pilot.soon = lambda: None
        yield pilot


async def until(pilot, condition):
    for _ in range(200):
        await pilot.pause(0.02)
        if condition():
            await pilot.pause(0.02)
            return
    raise AssertionError(f"still on {pilot.app.screen}")


def on(app, kind):
    return lambda: isinstance(app.screen, kind)


def put(*rules):
    with autopilot.changing(ME, create=True) as book:
        for rule in rules:
            book.put(rule)


def shop(**changes):
    return Rule(**({"senders": ["deals@shop.example.com"], "move": "archive", "on": True,
                    "since": int(time.time()) - 5} | changes))


async def open_autopilot(pilot):
    await pilot.press("A")
    await until(pilot, lambda: on(pilot.app, AutopilotScreen)() and pilot.app.screen.items is not None)
    return pilot.app.screen


async def confirm(pilot):
    await until(pilot, on(pilot.app, Confirm))
    question = pilot.app.screen.question
    await pilot.click("#confirm")
    return question



def text_of(app, selector):
    return str(app.screen.query_one(selector, Static).content)


async def test_write_practice_switch_on_and_undo(pilot):
    app, server = pilot.app, pilot.app.server
    screen = await open_autopilot(pilot)
    assert "Press n" in text_of(app, "#detail")
    await pilot.press("n")
    await until(pilot, lambda: on(app, RuleEditor)() and app.screen.items is not None)
    editor = app.screen
    editor.query_one("#sentence", Input).value = "newsletters from shop.example.com older than 7 days -> archive"
    await until(pilot, lambda: not editor.problem)
    assert "anyone at shop.example.com" in text_of(app, "#reading")
    assert editor.query_one("#senders", Input).value == "*@shop.example.com"
    assert editor.query_one("#lists", Select).value is True
    await pilot.press("ctrl+s")
    await until(pilot, lambda: app.screen is screen and screen.shown)
    rule = screen.shown[0]
    assert not rule.on and screen._status(rule) == "Practicing"

    await pilot.press("o")
    question = await confirm(pilot)
    assert "unless it's starred" in question and "stays as it is" in question
    await until(pilot, lambda: screen.shown and screen.shown[0].on)
    await app.pilot.run()
    assert not server.boxes["Archive"]

    put(shop(subject_has=["flash"], mark_read=True))
    await app.pilot.run()
    server.add(SHOP, "Flash sale")
    await app.pilot.run()
    assert server.subjects("Archive") == ["Flash sale"]
    screen._load()
    await pilot.press("f", "f")
    await until(pilot, lambda: screen.view == ACTIVITY and screen.shown)
    await pilot.press("z")
    await confirm(pilot)
    await until(pilot, lambda: not server.boxes["Archive"])
    assert server.subjects("INBOX")[-1] == "Flash sale"


async def test_form_and_sentence_follow_each_other(pilot):
    app = pilot.app
    await open_autopilot(pilot)
    await pilot.press("n")
    await until(pilot, lambda: on(app, RuleEditor)() and app.screen.items is not None)
    editor = app.screen
    await pilot.press("ctrl+s")
    assert app.screen is editor  # nothing to save yet
    editor.query_one("#senders", Input).value = "boss, *@example.net"
    await pilot.pause()
    assert "what to do" in text_of(app, "#reading")
    editor.query_one("#star", Checkbox).value = True
    await until(pilot, lambda: not editor.problem)
    sentence = editor.query_one("#sentence", Input)
    assert sentence.value == "mail from ann@example.org or *@example.net → star"
    editor.query_one("#move", Select).value = "folder:Work"
    await until(pilot, lambda: "Starred mail" in editor.problem)
    editor.query_one("#star", Checkbox).value = False
    await until(pilot, lambda: sentence.value.endswith("move to Work"))
    editor.query_one("#senders", Input).value = "nobody I know"
    await until(pilot, lambda: "Who is" in editor.problem)
    sentence.value = "from boss → star"
    await until(pilot, lambda: not editor.problem)
    assert editor.query_one("#move", Select).value == ""
    await pilot.press("escape")
    await confirm(pilot)
    await until(pilot, on(app, AutopilotScreen))
    assert not autopilot.load(ME).rules


async def test_editing_an_active_rule_makes_it_practice(pilot):
    app = pilot.app
    put(shop())
    screen = await open_autopilot(pilot)
    for name, value, still_on in (("cap", "40", True), ("subject_has", "sale", False)):
        await pilot.press("e")
        await until(pilot, lambda: on(app, RuleEditor)() and app.screen.items is not None)
        app.screen.query_one(f"#{name}", Input).value = value
        await pilot.pause()
        await pilot.press("ctrl+s")
        await until(pilot, lambda: app.screen is screen and screen.shown[0].on == still_on
                    and screen.shown[0].cap == 40)


async def test_run_on_existing_mail_asks_with_the_count(pilot):
    app, server = pilot.app, pilot.app.server
    put(shop(on=False))
    await open_autopilot(pilot)
    await pilot.press("r")
    await until(pilot, on(app, Confirm))
    assert "10 messages" in app.screen.question and "1 message will stay" in app.screen.question
    await pilot.press("escape")
    await pilot.pause(0.05)
    assert not server.boxes["Archive"]
    await pilot.press("r")
    await confirm(pilot)
    await until(pilot, lambda: on(app, AutopilotScreen)() and len(server.boxes["Archive"]) == 10)
    assert server.subjects("INBOX") == ["Lunch?", "Best sale"]
    assert not autopilot.load(ME).rules[0].on


@pytest.mark.parametrize("downs, archived, on_after", [(1, 3, True), (2, 0, True), (3, 0, False)])
async def test_too_many_asks_when_opened(pilot, downs, archived, on_after):
    app, server = pilot.app, pilot.app.server
    put(shop(cap=2))
    await app.pilot.run()
    for i in range(3):
        server.add(SHOP, f"new {i}")
    await app.pilot.run()
    assert not server.boxes["Archive"]
    await pilot.pause()
    assert any("Paused" in n.message for n in app._notifications)
    await pilot.press("A")
    await until(pilot, on(app, Pick))
    assert "3 messages at once" in app.screen.heading
    await pilot.press(*["j"] * downs, "enter")
    if archived:
        await confirm(pilot)
    rule = autopilot.load(ME).rules[0]
    await until(pilot, lambda: not autopilot.load(ME).state(rule).held and on(app, AutopilotScreen)())
    assert len(server.boxes["Archive"]) == archived
    assert autopilot.load(ME).rules[0].on == on_after
    await app.pilot.run()
    assert len(server.boxes["Archive"]) == archived


async def test_rules_update_an_open_inbox(pilot):
    app, server = pilot.app, pilot.app.server
    put(shop())
    await app.pilot.run()
    await pilot.press("1")
    await until(pilot, lambda: on(app, MailScreen)() and app.screen.threads)
    server.add(SHOP, "new")
    app.screen.action_refresh()
    await until(pilot, lambda: "new" in [t.latest.subject for t in app.screen.threads])
    await app.pilot.run()
    await until(pilot, lambda: "new" not in [t.latest.subject for t in app.screen.threads])
    await pilot.press("A")
    await until(pilot, on(app, AutopilotScreen))
    await pilot.press("escape")
    await until(pilot, on(app, MailScreen))


async def test_suggestions_are_never_switched_on(pilot):
    app = pilot.app
    insights.save(ME, scan(Mailbox(Account(ME, "yahoo"))))
    screen = await open_autopilot(pilot)
    await pilot.press("f")
    await until(pilot, lambda: screen.view == IDEAS and screen.shown)
    count, first = len(screen.shown), screen.shown[0]
    assert "opened" in first.why and not autopilot.exists(ME)
    await pilot.press("d")
    await until(pilot, lambda: len(screen.shown) == count - 1 and first.key not in [i.key for i in screen.shown])
    await pilot.press("enter")
    await until(pilot, lambda: on(app, RuleEditor)() and app.screen.items is not None)
    await pilot.press("ctrl+s")
    await until(pilot, lambda: app.screen is screen and isinstance(screen.selected, Rule))
    assert [r.on for r in autopilot.load(ME).rules] == [False]


async def test_reorder_and_delete(pilot):
    app = pilot.app
    put(shop(subject_has=["a"]), shop(subject_has=["b"]))
    screen = await open_autopilot(pilot)
    await pilot.press("J")
    await until(pilot, lambda: [r.subject_has for r in screen.shown] == [["b"], ["a"]] and screen.rows.highlighted == 1)
    await pilot.press("d")
    await confirm(pilot)
    await until(pilot, lambda: [r.subject_has for r in screen.shown] == [["b"]])


async def test_no_rules_means_no_extra_connections(pilot):
    app = pilot.app
    await app.pilot.run()
    assert not app.server.log and on(app, HomeScreen)()
