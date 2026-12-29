from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from textual.widgets import Static

from gmail_tui import accounts, edition, insights, localdata, people
from gmail_tui.accounts import Account
from gmail_tui.client import MailError
from gmail_tui.edition import anniversaries, build, excerpt, next_number
from gmail_tui.models import Email
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.edition import Card, EditionScreen, StoryScreen
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen

from fake_imap import Server, ServerClient

ME = "me@example.com"
ACCOUNT = Account(ME, "yahoo")
NOW = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
SEEN = "\\Seen"
LIST = {"List_Id": "<news.example.com>"}


def before(**ago):
    return NOW - timedelta(**ago)


def year_ago(years=1):
    return edition._shift(NOW.date(), years=years) or NOW.date() - timedelta(days=365 * years)


def stock(server):
    server.add("Ann Lee <ann@example.org>", "Can you send the keys by Friday?", date=before(days=3),
               Message_ID="<keys@x>").body = (
        "Hi,\r\n\r\nThe movers come on Friday morning, so we need the keys the evening before. "
        "Could you leave them with the neighbours?\r\n\r\n> older text\r\n")
    server.add("Bo <bo@example.net>", "Lunch", date=before(days=1), Message_ID="<lunch@x>")
    server.add("Cy <cy@example.org>", "Photos?", date=before(days=2), Message_ID="<photos@x>")
    server.add("noreply@bank.example.com", "Urgent: your statement?", date=before(hours=3))
    server.add("Dee <dee@example.org>", "Answered?", date=before(days=4), Message_ID="<done@x>")
    server.add("Me <me@example.com>", "Re: Answered?", "Sent", "dee@example.org", before(days=3),
               References="<done@x>")
    server.add("Me <me@example.com>", "Hello", "Sent", "Ann <ann@example.org>, cy@example.org", before(days=20))
    for day in range(1, 12):
        server.add("The Weekly Read <hello@weekly.example.org>", f"Issue {day} [b]", date=before(days=day - 1, hours=1),
                   flags=[SEEN], **LIST).body = "View in your browser\r\n\r\nThis week: a long walk by the sea.\r\n"
        server.add("Deals <deals@shop.example.com>", f"Deal {day}", date=before(days=day - 1, hours=2), **LIST)
    then = datetime.combine(year_ago(), datetime.min.time()).replace(hour=15)
    server.add("Shop <s@shop.example.com>", "Old offer", "Archive", date=then, **LIST)
    server.add("Ann Lee <ann@example.org>", "The boat trip", "Archive", date=then)


@pytest.fixture
def client():
    accounts.save_active(ACCOUNT)
    client = ServerClient(ACCOUNT, Server())
    stock(client.server)
    return client


def search_on(server):
    """Teach the small server SEARCH ON."""
    plain = server._search

    def search(*args):
        if args[0] != "ON":
            return plain(*args)
        day = datetime.strptime(args[1], "%d-%b-%Y").date()
        found = [m for m in server.boxes[server.selected] if m.date.date() == day]
        return "OK", [" ".join(str(m.uid) for m in found).encode()]

    server._search = search


def test_front_page(client):
    search_on(client.server)
    paper = build(client, NOW.timestamp())
    assert paper.number == 1 and paper.day == NOW.date().isoformat()
    assert paper.lead.title == "Can you send the keys by Friday?"
    assert "you've written to Ann" in paper.lead.why.replace("You've", "you've")
    assert paper.lead.text.startswith("The movers") and "older text" not in paper.lead.text
    # Not the bank's robot, not what was answered, and not the lead again.
    assert [s.title for s in paper.waiting] == ["Photos?", "Lunch"]
    assert [s.who for s in paper.briefs] == ["The Weekly Read", "Deals"]
    assert paper.briefs[0].why == "You open 100% of these" and "browser" not in paper.briefs[0].text
    assert paper.past_title == "1 year ago"
    assert [s.title for s in paper.past] == ["The boat trip", "Old offer"]
    assert not any(command == "STORE" for command, *_ in client.server.log)
    assert localdata.path_for("edition", ME).stat().st_mode & 0o777 == 0o600
    assert edition.load(ME) == paper
    accounts.remove_account(ME)
    assert edition.load(ME) is None


def test_past_from_the_history_when_the_server_cant_search(client, monkeypatch):
    def fail(*args):
        raise MailError("no")

    monkeypatch.setattr(edition, "past_from_server", fail)
    record = insights.Record("Archive", 9, int(datetime.combine(year_ago(2), datetime.min.time()).timestamp()) + 3600,
                             False, "ann@example.org", "Ann", [], "Two years", "t")
    insights.save(ME, insights.Scan([record]))
    paper = build(client, NOW.timestamp())
    assert paper.past_title == "2 years ago" and paper.past[0].role == "archive" and paper.past[0].uids == [9]


def test_edition_numbers_count_days(client):
    first = build(client, NOW.timestamp())
    assert build(client, NOW.timestamp()).number == 1
    tomorrow = NOW.timestamp() + 86400
    assert next_number(first, tomorrow) == 2 and not edition.is_current(first, tomorrow)


def test_writing_in_another_conversation_counts_as_an_answer(client):
    client.server.add("Me <me@example.com>", "New subject", "Sent", "ann@example.org", before(hours=1))
    paper = build(client, NOW.timestamp())
    assert "keys" not in paper.lead.title


def test_an_empty_mailbox():
    accounts.save_active(ACCOUNT)
    paper = build(ServerClient(ACCOUNT, Server()), NOW.timestamp())
    assert paper.lead is None and not paper.waiting and not paper.past


def test_anniversaries_skip_days_that_dont_exist():
    days = dict(anniversaries(date(2028, 2, 29)))
    assert "1 year ago" not in days and days["4 years ago"] == date(2024, 2, 29)
    assert dict(anniversaries(date(2026, 1, 15)))["3 months ago"] == date(2025, 10, 15)


def test_excerpt():
    assert excerpt("one two three four", 9) == "one two…"
    assert excerpt("https://x.example/\n\nHi there\n--\nsignature", 50) == "Hi there"
    assert excerpt("Yes.\nOn Monday Ann wrote:\n> no", 50) == "Yes."


# --- on screen ---


class App(GmailApp):
    def make_client(self, account, secret=None):
        client = ServerClient(account, Server())
        stock(client.server)
        search_on(client.server)

        def read_thread(folder, uids, key):
            message = next(m for m in client.server.boxes[folder] if m.uid == uids[0])
            return [Email(m.uid, m.headers["Subject"], m.headers["From"], body=m.body) for m in [message]], 0

        client.read_thread = read_thread
        return client


async def until(pilot, condition):
    for _ in range(200):
        await pilot.pause(0.02)
        if condition():
            await pilot.pause(0.02)
            return
    raise AssertionError(f"still on {pilot.app.screen}")


def printed(app):
    return lambda: isinstance(app.screen, EditionScreen) and app.screen.edition and app.screen.query(Card)


@pytest.mark.parametrize("width, columns", [(60, 1), (80, 2), (110, 2), (160, 3)])
async def test_columns_and_opening(width, columns):
    accounts.save_active(ACCOUNT)
    app = App()
    async with app.run_test(size=(width, 45)) as pilot:
        await pilot.press("B")
        await until(pilot, printed(app))
        paper = app.screen
        assert len({paper.query_one(f"#{name}").region.x for name in ("front", "waiting", "briefs")}) == columns
        assert all(card.region.right <= width for card in paper.query(Card))
        assert paper.focused.item is paper.edition.lead
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, StoryScreen) and app.screen.emails)
        assert app.screen.emails[0].subject == paper.edition.lead.title
        await pilot.press("escape")
        await until(pilot, lambda: app.screen is paper)
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(app.screen, HomeScreen))


async def test_cached_for_the_day_and_printed_again():
    accounts.save_active(ACCOUNT)
    app = App()
    async with app.run_test(size=(110, 45)) as pilot:
        await pilot.press("B")
        await until(pilot, printed(app))
        made = app.screen.edition
        await pilot.press("escape")
        reads = len(app.client.server.log)
        await pilot.press("B")
        await until(pilot, printed(app))
        assert len(app.client.server.log) == reads and app.screen.edition == made
        app.client.server.add("Ann <ann@example.org>", "Urgent: call me?", date=datetime.now(),
                              flags=["\\Flagged"])
        await pilot.press("ctrl+r")
        await until(pilot, lambda: app.screen.edition.lead.title == "Urgent: call me?")
        assert app.screen.edition.number == 1

        # Everything opens, also old mail and numbers.
        for card in list(app.screen.query(Card)):
            card.action_open()
            await until(pilot, lambda: not isinstance(app.screen, EditionScreen))
            if isinstance(app.screen, StoryScreen):
                await until(pilot, lambda: app.screen.emails)
                assert app.screen.emails[0].subject == card.item.title
            app.pop_screen()
            await until(pilot, lambda: isinstance(app.screen, EditionScreen))
        await pilot.press("right", "left", "j", "k", "pagedown")


async def test_no_connection_shows_the_last_paper(monkeypatch):
    accounts.save_active(ACCOUNT)
    app = App()
    async with app.run_test(size=(110, 45)) as pilot:
        old = replace(build(app.client, NOW.timestamp()), day="2020-01-01", number=7)
        edition.save(ME, old)

        def fail(*args):
            raise MailError("Can't reach Yahoo")

        app.client.list_messages = fail
        await pilot.press("1")
        await until(pilot, lambda: isinstance(app.screen, MailScreen))
        await pilot.press("B")
        await until(pilot, printed(app))
        note = str(app.screen.query_one("#colophon", Static).content)
        assert "Can't reach" in note and "earlier edition" in note and app.screen.edition.number == 7
        assert people.load(ME) == {}
