from datetime import datetime

import pytest
from textual.widgets import Input, Static

from gmail_tui import accounts, insights, people, unsubscribe
from gmail_tui.accounts import Account
from gmail_tui.tui.charts import Heatmap
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.declutter import DeclutterScreen
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.insights import InsightsScreen
from gmail_tui.tui.screens.people import PeopleScreen, PersonCard
from gmail_tui.tui.screens.scan import ScanDialog
from gmail_tui.unsubscribe import UnsubscribeError

from fake_mailbox import ME, App, Mailbox, scan

ACCOUNT = Account(ME, "yahoo")


async def until(pilot, condition):
    for _ in range(150):
        await pilot.pause(0.02)
        if condition():
            await pilot.pause(0.02)
            return
    raise AssertionError(f"still on {pilot.app.screen}")


def on(app, kind):
    return lambda: isinstance(app.screen, kind)


def shown(app, selector):
    return str(app.screen.query_one(selector, Static).content)


@pytest.fixture
async def fresh():
    accounts.save_active(ACCOUNT)
    app = App()
    async with app.run_test(size=(120, 50)) as pilot:
        yield pilot


@pytest.fixture
async def scanned():
    accounts.save_active(ACCOUNT)
    insights.save(ME, scan(Mailbox(ACCOUNT)))
    app = App()
    async with app.run_test(size=(120, 50)) as pilot:
        yield pilot


async def open_declutter(pilot):
    app = pilot.app
    await pilot.press("6")
    await until(pilot, lambda: on(app, InsightsScreen)() and app.screen.query(Heatmap))
    await pilot.press("d")
    await until(pilot, lambda: on(app, DeclutterScreen)() and app.screen.shown)
    return app.screen


async def test_first_scan_shows_the_dashboard(fresh):
    app = fresh.app
    await fresh.press("6")
    await until(fresh, lambda: on(app, InsightsScreen)() and app.screen.ready)
    await fresh.press("d", "p")  # nothing to show there yet
    assert isinstance(app.screen, InsightsScreen)
    await fresh.press("enter")
    await until(fresh, lambda: on(app, InsightsScreen)() and app.screen.query(Heatmap))
    assert "Daily Deals has sent" in shown(app, "#insight-notes")
    assert insights.load(ME)
    heatmap = app.screen.query_one(Heatmap)
    heatmap.focus()
    await fresh.press("left", "up")
    assert (heatmap.today - heatmap.picked).days == 8
    await fresh.click(Heatmap, offset=(7, 3))
    assert heatmap.picked == heatmap._day_at(5, 2)
    await fresh.press("m")
    assert isinstance(app.screen, InsightsScreen)  # everything was read already


async def test_stopping_the_first_scan_keeps_a_part(fresh, monkeypatch):
    monkeypatch.setattr(insights, "PAGE", 10)
    app = fresh.app
    await fresh.press("6")
    await until(fresh, lambda: on(app, InsightsScreen)() and app.screen.ready)
    app.client.gate.clear()
    await fresh.press("enter")
    await until(fresh, on(app, ScanDialog))
    await fresh.press("escape")
    app.client.gate.set()
    await until(fresh, on(app, InsightsScreen))
    assert len(insights.load(ME).records) == 10


async def test_stopping_a_later_scan_keeps_the_old_one(scanned):
    app, before = scanned.app, insights.load(ME)
    await scanned.press("6")
    await until(scanned, lambda: on(app, InsightsScreen)() and app.screen.query(Heatmap))
    app.client.gate.clear()
    await scanned.press("ctrl+r")
    await until(scanned, on(app, ScanDialog))
    await scanned.press("escape")
    app.client.gate.set()
    await until(scanned, on(app, InsightsScreen))
    assert insights.load(ME) == before


async def test_trash_a_sender_asks_with_the_exact_count(scanned):
    app = scanned.app
    screen = await open_declutter(scanned)
    client = app.client
    deals = "<deals@shop.example.com>"
    mine = [m for f in ("INBOX", "Archive") for m in client.mail[f] if deals in m.sender]
    mine[0].starred = True
    await scanned.press("t")
    await until(scanned, on(app, Confirm))
    assert f"Move {len(mine) - 1:,} messages" in app.screen.question
    assert "1 starred message will stay" in app.screen.question
    await scanned.press("enter")  # Cancel has the focus
    await until(scanned, on(app, DeclutterScreen))
    assert not client.mail["Trash"]

    await scanned.press("t")
    await until(scanned, on(app, Confirm))
    await scanned.click("#confirm")
    await until(scanned, lambda: on(app, DeclutterScreen)() and screen.shown[0].name != "Daily Deals")
    assert len(client.mail["Trash"]) == len(mine) - 1
    assert all(count <= 100 for kind, _, count, *_ in client.calls if kind == "move")
    left = [r for r in insights.load(ME).records if r.address == "deals@shop.example.com"]
    assert len(left) == 1


async def test_failed_move_reports_and_keeps_the_rest(scanned):
    app = scanned.app
    await open_declutter(scanned)
    app.client.fail_move = True
    before = len(insights.load(ME).records)
    await scanned.press("t")
    await until(scanned, on(app, Confirm))
    await scanned.click("#confirm")
    await until(scanned, on(app, DeclutterScreen))
    assert len(insights.load(ME).records) == before and app.pending == 0


async def test_one_click_only_after_confirming(scanned, monkeypatch):
    app, sent = scanned.app, []
    monkeypatch.setattr(unsubscribe, "one_click", sent.append)
    screen = await open_declutter(scanned)
    await scanned.press("x")
    await until(scanned, on(app, Confirm))
    assert "shop.example.com" in app.screen.question and not sent
    await scanned.press("escape")
    await until(scanned, on(app, DeclutterScreen))
    assert not sent and not unsubscribe.load_history(ME)
    await scanned.press("x")
    await until(scanned, on(app, Confirm))
    await scanned.click("#confirm")
    await until(scanned, lambda: on(app, DeclutterScreen)() and screen.history)
    assert [m.target for m in sent] == ["https://shop.example.com/u?id=1"]
    assert "deals@shop.example.com" in unsubscribe.load_history(ME)


async def test_failed_one_click_offers_the_browser(scanned, monkeypatch):
    app, opened = scanned.app, []

    def fail(method):
        raise UnsubscribeError("shop.example.com refused")

    monkeypatch.setattr(unsubscribe, "one_click", fail)
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    screen = await open_declutter(scanned)
    await scanned.press("x")
    await until(scanned, on(app, Confirm))
    first = app.screen
    await scanned.click("#confirm")
    await until(scanned, lambda: on(app, Confirm)() and app.screen is not first)
    assert "refused" in app.screen.question and "browser" in app.screen.question and not opened
    await scanned.click("#confirm")
    await until(scanned, lambda: on(app, DeclutterScreen)() and screen.history)
    assert opened == ["https://shop.example.com/u?id=1"]


async def test_unsubscribe_by_email_from_the_inbox(fresh):
    app = fresh.app
    message = app.client.add(
        "INBOX", "Club [x] <club@example.com>", ME, "hi", datetime.now(),
        bulk=True, list_unsubscribe="<mailto:leave@lists.example.org?subject=bye>",
    )
    await fresh.press("1")
    await until(fresh, lambda: on(app, MailScreen)() and app.screen.threads)
    assert app.screen.threads[0].uids == [message.uid]
    await fresh.press("x")
    await until(fresh, on(app, Confirm))
    question = app.screen.question
    assert "leave@lists.example.org" in question and "isn't example.com" in question
    await fresh.click("#confirm")
    await until(fresh, lambda: on(app, MailScreen)() and app.client.sent)
    assert app.client.sent[0]["To"] == "leave@lists.example.org"
    assert app.client.sent[0]["Subject"] == "bye"


async def test_people_filters_notes_and_compose(scanned):
    app = scanned.app
    await scanned.press("1")
    await until(scanned, lambda: on(app, MailScreen)() and app.screen.threads)
    await scanned.press("P")
    await until(scanned, lambda: on(app, PeopleScreen)() and app.screen.shown)
    screen = app.screen
    assert [p.name for p in screen.shown] == ["Ann Lee", "Bo Berg", "Cy"]
    assert "You haven't replied to" in shown(app, "#detail")
    await scanned.press("f", "f")
    assert [p.name for p in screen.shown] == ["Bo Berg"] and "losing touch" in shown(app, "#detail")
    await scanned.press("f", "slash", "c", "y", "enter")
    assert [p.name for p in screen.shown] == ["Cy"]
    await scanned.press("n")
    await until(scanned, lambda: app.screen is not screen)
    await scanned.press("C", "a", "p", "ctrl+s")
    await until(scanned, lambda: app.screen is screen and screen.selected.nickname)
    assert people.load(ME)["cy@example.org"].nickname == "Cap"
    await scanned.press("c")
    await until(scanned, on(app, ComposeScreen))
    assert app.screen.query_one("#to", Input).value == "Cy <cy@example.org>"


async def test_person_card_without_a_scan(fresh):
    app = fresh.app
    await fresh.press("1")
    await until(fresh, lambda: on(app, MailScreen)() and app.screen.threads)
    await fresh.press("p")
    await until(fresh, lambda: on(app, PersonCard)() and "From them" in shown(app, "#card"))
    await fresh.press("p")
    await until(fresh, on(app, MailScreen))


async def test_compose_completes_people(scanned):
    app = scanned.app
    await until(scanned, lambda: app.known_addresses)
    await scanned.press("3")
    await until(scanned, on(app, ComposeScreen))
    await scanned.press(*"bo b")
    await until(scanned, lambda: app.screen.query_one("#to", Input)._suggestion)
    await scanned.press("right")
    assert app.screen.query_one("#to", Input).value == "bo berg <bo@example.net>"


async def test_people_on_a_narrow_terminal(scanned):
    await scanned.resize_terminal(70, 30)
    screen = await open_declutter(scanned)
    assert screen.query_one("#split-list").size.width > 60
    assert screen.query_one("#split-detail").size.height > 5
