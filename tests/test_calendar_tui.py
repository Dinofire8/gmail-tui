from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from textual.widgets import Button, Input, OptionList, Select, Static, Switch
from test_calendar import INVITE, SECRET, Response, GOOD
from test_tui import App, FakeClient, settle

from gmail_tui import accounts, config
from gmail_tui.accounts import Account
from gmail_tui.calendar import events, feeds, quickadd
from gmail_tui.calendar.events import Event, Occurrence
from gmail_tui.models import Email
from gmail_tui.tui import calendar_watch
from gmail_tui.tui.screens.calendar import CalendarScreen, MonthGrid, free_slots
from gmail_tui.tui.screens.calendar_feeds import AddFeed, FeedsScreen
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.event import EventCard, EventForm, QuickAdd, read_moment
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.invite import InviteCard, event_from

ZONE = ZoneInfo("America/New_York")
NOW = datetime(2027, 1, 12, 10, 20, tzinfo=ZONE)  # a Tuesday


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(events, "zone", lambda: ZONE)
    monkeypatch.setattr(events, "now", lambda: NOW)


def at(*args):
    return datetime(*args, tzinfo=ZONE)


def text(screen, selector):
    return str(screen.query_one(selector, Static).content)


async def write(pilot, words):
    names = {" ": "space", ":": "colon", "-": "minus"}
    for letter in words:
        await pilot.press(names.get(letter, letter))
    await settle(pilot)


@pytest.fixture
async def cal():
    accounts.save_active(Account("me@example.com", "gmail"))
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("i")
        await settle(pilot)
        assert isinstance(app.screen, CalendarScreen)
        yield pilot


def saved(app, start=date(2027, 1, 1), end=date(2027, 3, 1)):
    return app.calendar_watch.book.between(start, end)


async def test_moving_around(cal):
    screen = cal.app.screen
    for key, day in (
        ("l", date(2027, 1, 13)), ("down", date(2027, 1, 20)), ("k", date(2027, 1, 13)), ("left", date(2027, 1, 12)),
        ("right_square_bracket", date(2027, 2, 12)), ("pageup", date(2027, 1, 12)), ("h", date(2027, 1, 11)),
        ("t", date(2027, 1, 12)),
    ):
        await cal.press(key)
        assert screen.day == day, key
    await cal.press("g")
    await settle(cal)
    await write(cal, "3 mar")
    await cal.press("enter")
    await settle(cal)
    assert screen.day == date(2027, 3, 3) and "March" in screen.query_one(MonthGrid).border_title
    await cal.click(MonthGrid, offset=(2, 3))
    await settle(cal)
    assert screen.day == date(2027, 3, 1)


async def test_quick_add_edit_and_delete(cal):
    app = cal.app
    await cal.press("l", "n")
    await settle(cal)
    await write(cal, "lunch [red] 1pm")
    assert "Wed 13 Jan, 13:00–14:00" in text(app.screen, "#quick-preview")
    await cal.press("enter")
    await settle(cal)
    [item] = saved(app)
    assert item.title == "Lunch [red]" and item.start == at(2027, 1, 13, 13)
    assert "1 event, 1h busy" in text(app.screen, "#day-head")
    # Another at the same time gets a warning.
    await cal.press("n")
    await settle(cal)
    await write(cal, "call 1:30pm")
    assert "Overlaps with Lunch [red]" in text(app.screen, "#quick-clash")
    await cal.press("escape")
    await settle(cal)
    await cal.press("e")
    await settle(cal)
    assert isinstance(app.screen, EventForm)
    app.screen.query_one("#event-start", Input).value = "2027-01-14 15:00"
    app.screen.query_one("#event-place", Input).value = "Here"
    await cal.press("ctrl+s")
    await settle(cal)
    [item] = saved(app)
    assert (item.start, item.end, item.location) == (at(2027, 1, 14, 15), at(2027, 1, 14, 16), "Here")
    assert app.screen.day == date(2027, 1, 14)
    await cal.press("d")
    await settle(cal)
    assert isinstance(app.screen, Confirm)
    await cal.press("escape")
    await settle(cal)
    assert len(saved(app)) == 1
    await cal.press("d")
    await settle(cal)
    await cal.click("#confirm")
    await settle(cal)
    assert saved(app) == []


async def test_nothing_is_saved_until_it_makes_sense(cal):
    app = cal.app
    await cal.press("n")
    await settle(cal)
    await write(cal, "lunch")
    await cal.press("enter")
    await settle(cal)
    assert isinstance(app.screen, QuickAdd) and saved(app) == []
    await cal.press("ctrl+o")
    await settle(cal)
    assert isinstance(app.screen, EventForm)
    form = app.screen
    assert form.query_one("#event-title", Input).value == "lunch"
    form.query_one("#event-end", Input).value = "2027-01-01 10:00"
    await cal.press("ctrl+s")
    await settle(cal)
    assert app.screen is form and saved(app) == []
    form.query_one("#event-all-day", Switch).value = True
    form.query_one("#event-end", Input).value = "2027-01-13"
    form.query_one("#event-repeats", Select).value = "FREQ=YEARLY"
    await settle(cal)
    await cal.press("ctrl+s")
    await settle(cal)
    [item] = saved(app)
    assert item.all_day and item.last_day == date(2027, 1, 13) and item.repeats
    assert isinstance(app.screen, CalendarScreen)


async def test_one_of_a_series(cal):
    app = cal.app
    start = at(2027, 1, 12, 14)
    app.calendar_watch.book.add(Event("Sync", start, start + timedelta(hours=1), rrule="FREQ=WEEKLY;BYDAY=TU"))
    app.screen.reload()
    await settle(cal)
    await cal.press("j", "tab", "enter")
    await settle(cal)
    assert isinstance(app.screen, EventCard)
    await cal.press("d")
    await settle(cal)
    assert isinstance(app.screen, Pick)
    await cal.press("enter")
    await settle(cal)
    await cal.click("#confirm")
    await settle(cal)
    assert [o.start.day for o in saved(app, end=date(2027, 2, 1))] == [12, 26]
    await cal.press("t", "e")
    await settle(cal)
    await cal.press("j", "enter")  # all of them
    await settle(cal)
    app.screen.query_one("#event-start", Input).value = "2027-01-13 14:00"
    await cal.press("ctrl+s")
    await settle(cal)
    assert [o.start.day for o in saved(app, end=date(2027, 2, 1))] == [13, 27]


async def test_small_terminals_and_themes(cal):
    app = cal.app
    app.calendar_watch.book.add(Event("会議 with a long name", at(2027, 1, 12, 9), at(2027, 1, 12, 17)))
    app.screen.reload()
    for size in ((62, 30), (30, 16), (12, 6), (200, 60)):
        await cal.resize_terminal(*size)
        await settle(cal)
        grid = app.screen.query_one(MonthGrid)
        assert all(line.cell_len <= max(21, grid.size.width) for line in grid.render().split("\n"))
    for theme in ("textual-light", "textual-ansi", "ansi-dark"):
        if theme in app.available_themes:
            app.theme = theme
            await settle(cal)
    assert app.is_running


async def test_subscription_is_read_only_and_errors_hide_the_address(cal, monkeypatch):
    app = cal.app
    answers = [RuntimeError(SECRET), GOOD.replace(b"20260310", b"20270112")]

    def fake(address):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr(feeds, "_open", fake)
    await cal.press("s")
    await settle(cal)
    await cal.press("a")
    await settle(cal)
    assert isinstance(app.screen, AddFeed)
    app.screen.query_one("#feed-name", Input).value = "Work"
    app.screen.query_one("#feed-address", Input).value = SECRET
    assert "hush" not in app.export_screenshot()
    await cal.click("#subscribe")
    await settle(cal)
    assert "Couldn't download" in text(app.screen, "#feed-status")
    await cal.click("#subscribe")
    await settle(cal)
    assert isinstance(app.screen, FeedsScreen)
    await cal.press("escape")
    await settle(cal)
    assert app.screen._highlighted().feed == "Work"
    await cal.press("e")
    await settle(cal)
    assert isinstance(app.screen, CalendarScreen)
    await cal.press("s")
    await settle(cal)
    await cal.press("d")
    await settle(cal)
    await cal.click("#confirm")
    await settle(cal)
    assert feeds.load_feeds() == [] and saved(app) == []


async def test_free_time(cal):
    app = cal.app
    app.calendar_watch.book.add(Event("Busy", at(2027, 1, 12, 10), at(2027, 1, 12, 16, 10)))
    await cal.press("f")
    await settle(cal)
    assert isinstance(app.screen, Pick) and app.screen.items[0].endswith("16:15–18:00  1h 45m")
    await cal.press("enter")
    await settle(cal)
    await write(cal, "gym")
    await cal.press("enter")
    await settle(cal)
    assert [o.start for o in saved(app) if o.title == "Gym"] == [at(2027, 1, 12, 16, 15)]
    assert free_slots([], at(2027, 1, 16, 9), days=2) == []  # a weekend


async def test_damaged_calendar_is_reported(cal):
    path = config.CONFIG_DIR / "calendar.ics"
    path.write_text("nonsense")
    cal.app.screen.reload()
    await settle(cal)
    await cal.press("n")
    await settle(cal)
    await write(cal, "lunch 1pm")
    await cal.press("enter")
    await settle(cal)
    assert isinstance(cal.app.screen, QuickAdd) and path.read_text() == "nonsense"


async def test_home_shows_next_event_and_reminds_once():
    app = App()
    accounts.save_active(Account("me@example.com", "gmail"))
    book = app.calendar_watch.book
    book.add(quickadd.parse("[b]lunch[/x] at Luigi's 10:28", NOW, 10).event)
    app.calendar_watch.since = NOW
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert "[b]lunch[/x] · in 8 min · Luigi's" in text(app.screen, "#home-next")
        assert len(app._notifications) == 1
        app.calendar_watch.tick()
        await settle(pilot)
        assert len(app._notifications) == 1


def test_which_reminders_are_due():
    def item(start, remind=None, feed=""):
        return Occurrence("x", start, start + timedelta(hours=1), remind=remind, feed=feed)

    def shown(entry, since=NOW):
        return bool(calendar_watch.due([entry], NOW, since, 10))

    assert shown(item(NOW + timedelta(minutes=10), 10))
    assert not shown(item(NOW + timedelta(minutes=11), 10))
    assert not shown(item(NOW + timedelta(minutes=5)))  # no reminder wanted
    assert shown(item(NOW + timedelta(minutes=5), feed="Work"))
    assert not shown(item(NOW - timedelta(minutes=5), 10))  # already started
    assert not shown(item(NOW + timedelta(hours=5), 1440))  # was due before the app started
    assert shown(item(NOW + timedelta(hours=5), 1440), NOW - timedelta(days=1))


def test_typed_moments():
    assert read_moment("2027-01-14 9:05", False) == at(2027, 1, 14, 9, 5)
    assert read_moment("thu 3pm", False) == at(2027, 1, 14, 15)
    assert read_moment("15", False, date(2027, 1, 14)) == at(2027, 1, 14, 15)
    assert read_moment("thu", True) == date(2027, 1, 14)
    for bad in ("", "soon", "2027-02-30 10:00", "thu", "every fri 3pm"):
        with pytest.raises(ValueError):
            read_moment(bad, False)


# --- mail ---


class InviteClient(FakeClient):
    method = "REQUEST"
    text = INVITE.replace("20260310", "20270114").replace("first.last+x@gmail.com", "me@example.com")

    def read_thread(self, folder, uids, key):
        return [Email(
            1, "Re: Kickoff [x]", "Olga <olga@example.com>", "me@example.com",
            date="Mon, 11 Jan 2027 10:00:00 -0500", body="Hi\n\nCan we meet tomorrow at 3pm?",
            calendars=[self.text.replace("METHOD:REQUEST", f"METHOD:{self.method}")] if self.method else [],
        )], 0


@pytest.fixture
async def mail(monkeypatch):
    accounts.save_active(Account("me@example.com", "gmail"))
    monkeypatch.setattr(App, "make_client", lambda self, account, secret=None: InviteClient(account, secret))
    app = App()
    async with app.run_test(size=(110, 40)) as pilot:
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, MailScreen)
        yield pilot


async def open_invite(pilot, method="REQUEST"):
    pilot.app.client.method = method
    await pilot.press("enter")
    await settle(pilot)
    await pilot.press("I")
    await settle(pilot)
    assert isinstance(pilot.app.screen, InviteCard)


async def test_answering_sends_only_after_choosing(mail):
    app = mail.app
    await open_invite(mail)
    assert app.client.sent == [] and saved(app) == []
    await mail.press("escape")
    await settle(mail)
    assert "press I to answer" in str(app.screen.query_one("#message", Static).content)
    assert app.client.sent == [] and saved(app) == []
    await mail.press("I")
    await settle(mail)
    app.client.fail = "offline"
    await mail.click("#accept")
    await settle(mail)
    assert isinstance(app.screen, InviteCard) and saved(app) == []
    assert app.focused.id == "accept"  # Enter tries again
    app.client.fail = None
    await mail.click("#maybe")
    await settle(mail)
    [message] = app.client.sent
    assert message["To"] == "olga@example.com" and "PARTSTAT=TENTATIVE" in calendar_part(message)
    [item] = saved(app)
    assert item.tentative and item.start == at(2027, 1, 14, 10)


def calendar_part(message):
    [part] = [p for p in message.walk() if p.get_content_type() == "text/calendar"]
    return part.get_content().replace("\r", "").replace("\n ", "")


async def test_answering_quietly_and_cancelling(mail):
    app = mail.app
    await open_invite(mail)
    app.screen.query_one("#tell", Switch).value = False
    await mail.click("#accept")
    await settle(mail)
    assert app.client.sent == [] and len(saved(app)) == 1
    await mail.press("escape")
    await open_invite(mail, "CANCEL")
    await mail.click("#remove")
    await settle(mail)
    assert saved(app) == [] and app.client.sent == []
    await mail.press("escape")
    await open_invite(mail, "CANCEL")
    assert app.screen.query_one("#remove", Button).disabled


async def test_event_from_a_message(mail):
    app = mail.app
    app.client.method = ""
    await mail.press("enter")
    await settle(mail)
    await mail.press("I")
    await settle(mail)
    assert isinstance(app.screen, MailScreen)
    await mail.press("E")
    await settle(mail)
    assert isinstance(app.screen, EventForm)
    assert app.screen.query_one("#event-start", Input).value == "2027-01-12 15:00"  # the day after it was sent
    await mail.press("ctrl+s")
    await settle(mail)
    [item] = saved(app)
    assert item.title == "Kickoff [x]" and "olga@example.com" in item.notes
    await mail.press("i")
    await settle(mail)
    assert isinstance(app.screen, CalendarScreen)
    assert app.screen.query_one("#agenda", OptionList).option_count == 1


def test_event_from_a_bare_message():
    event = event_from(Email(body="join https://meet.google.com/abc-defg-hij.", date="junk"))
    assert event.title == "Untitled" and event.location == "https://meet.google.com/abc-defg-hij"
    assert event.start == at(2027, 1, 13, 11)
