import email.policy
import io
import os
import ssl
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from urllib.error import HTTPError, URLError
from urllib.request import Request
from zoneinfo import ZoneInfo

import keyring
import pytest
from icalendar import Calendar

from gmail_tui import config
from gmail_tui.accounts import Account
from gmail_tui.calendar import events, feeds, invites, words
from gmail_tui.calendar.book import ALL, FOLLOWING, ONE, Book, BookError
from gmail_tui.calendar.events import Event, busy_minutes, heat
from gmail_tui.calendar.quickadd import find_date, find_when, parse
from gmail_tui.models import Email

ZONE = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=ZONE)  # a Wednesday
SECRET = "https://calendar.example.com/ical/hush-hush/basic.ics"


@pytest.fixture(autouse=True)
def new_york(monkeypatch):
    monkeypatch.setattr(events, "zone", lambda: ZONE)


def at(*args):
    return datetime(*args, tzinfo=ZONE)


def ics(*lines, method=""):
    head = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//test//"] + ([f"METHOD:{method}"] if method else [])
    return "\r\n".join([*head, *lines, "END:VCALENDAR", ""])


def vevent(*lines, uid="1"):
    return ("BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", *lines, "END:VEVENT")


# --- quick add ---


@pytest.mark.parametrize("text, title, start, end, place, rule", [
    ("lunch with Sam fri 1pm for 90m at Luigi's", "Lunch with Sam", at(2027, 1, 1, 13), at(2027, 1, 1, 14, 30), "Luigi's", ""),
    ("standup every weekday 9:30", "Standup", at(2026, 12, 31, 9, 30), at(2026, 12, 31, 10, 30), "", words.WEEKDAYS),
    ("yoga every other tue 6pm 5 times", "Yoga", at(2027, 1, 5, 18), at(2027, 1, 5, 19), "", "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;COUNT=5"),
    ("dinner tonight at 8", "Dinner", at(2026, 12, 30, 20), at(2026, 12, 30, 21), "", ""),
    ("coffee 9am", "Coffee", at(2026, 12, 31, 9), at(2026, 12, 31, 10), "", ""),
    ("meeting 11-1pm tomorrow", "Meeting", at(2026, 12, 31, 11), at(2026, 12, 31, 13), "", ""),
    ("party sat 11pm-1am", "Party", at(2027, 1, 2, 23), at(2027, 1, 3, 1), "", ""),
    ("work from 9 to 5 tomorrow", "Work", at(2026, 12, 31, 9), at(2026, 12, 31, 17), "", ""),
    ("visit at 12 Main St fri 2pm", "Visit", at(2027, 1, 1, 14), at(2027, 1, 1, 15), "12 Main St", ""),
    ("trip to Rome jan 12-14", "Trip to Rome", date(2027, 1, 12), date(2027, 1, 15), "", ""),
    ("vacation 5 jan for 3 days", "Vacation", date(2027, 1, 5), date(2027, 1, 8), "", ""),
    ("rent every month on the 1st", "Rent", date(2027, 1, 1), date(2027, 1, 2), "", "FREQ=MONTHLY;BYMONTHDAY=1"),
    ('"May day" may 1', "May day", date(2027, 5, 1), date(2027, 5, 2), "", ""),
    ("walk wed 9am", "Walk", at(2027, 1, 6, 9), at(2027, 1, 6, 10), "", ""),
    ("call mom in 2 hours", "Call mom", at(2026, 12, 30, 13), at(2026, 12, 30, 14), "", ""),
    ("swim 400m sat", "Swim 400m", date(2027, 1, 2), date(2027, 1, 3), "", ""),
    ("party 31 dec 10pm until 2am", "Party", at(2026, 12, 31, 22), at(2027, 1, 1, 2), "", ""),
    ("gym 7am every monday until 3 mar", "Gym", at(2027, 1, 4, 7), at(2027, 1, 4, 8), "", "FREQ=WEEKLY;BYDAY=MO;UNTIL=20270304T045959Z"),
])
def test_quick_add(text, title, start, end, place, rule):
    parsed = parse(text, NOW)
    assert parsed.problem == ""
    event = parsed.event
    assert (event.title, event.start, event.end, event.location, event.rrule) == (title, start, end, place, rule)


@pytest.mark.parametrize("text", [
    "", "lunch", "feb 30 thing", "standup daily 25:00", "x every 0 days", "fri 1pm", "x in 99999 years",
    "x in 999999999999 hours", "\0", "every", "at", "for for for", "x every 40th",
])
def test_quick_add_says_what_is_wrong(text):
    assert parse(text, NOW).problem


def test_quick_add_details():
    assert "month/day" in parse("dentist 3/4 10am", NOW).guessed
    assert "15:00" in parse("coffee at 3", NOW).guessed
    parsed = parse("lunch fri 1pm at Luigi's", NOW)
    text = "lunch fri 1pm at Luigi's"
    assert {(text[a:b].strip(), kind) for a, b, kind in parsed.spans} == {
        ("fri", "date"), ("1pm", "time"), ("Luigi's", "place"),
    }
    assert parse("lunch 1pm", NOW, on=date(2027, 2, 3)).event.start == at(2027, 2, 3, 13)
    assert parse("lunch", NOW, on=date(2027, 2, 3)).event is None
    # 2:30 doesn't exist on the day the clocks go forward.
    assert parse("x 14 mar 2027 02:30", NOW).event.start == at(2027, 3, 14, 3, 30)
    # Two hours of real time, across the change.
    event = parse("x 14 mar 2027 1am for 2 hours", NOW).event
    assert event.end.hour == 4


def test_find_in_message():
    assert find_when("Hi,\n\nCan we meet on Friday at 3pm? Thanks\n> or mon 9am", NOW) == (
        at(2027, 1, 1, 15), at(2027, 1, 1, 16))
    assert find_when("Nothing to see", NOW) is None
    assert find_date("next fri", NOW) == date(2027, 1, 8) and find_date("blah", NOW) is None


# --- storage ---


def standup(book):
    start = at(2026, 3, 2, 9, 30)
    return book.add(Event("Standup", start, start + timedelta(minutes=30), rrule="FREQ=WEEKLY;BYDAY=MO", remind=10))


def march(book):
    return book.between(date(2026, 3, 1), date(2026, 4, 1))


def test_series_keeps_its_clock_time_across_dst():
    book = Book()
    standup(book)
    found = march(book)
    assert [o.start.day for o in found] == [2, 9, 16, 23, 30]
    assert {o.start.hour for o in found} == {9}
    assert found[0].start.utcoffset() != found[1].start.utcoffset()
    assert found[0].repeats and found[0].remind == 10
    assert (config.CONFIG_DIR / "calendar.ics").stat().st_mode & 0o777 == 0o600
    assert b"VTIMEZONE" in (config.CONFIG_DIR / "calendar.ics").read_bytes()


def test_change_and_delete_parts_of_a_series():
    book = Book()
    uid = standup(book)
    second, third = march(book)[1:3]
    book.delete(uid, ONE, second.original)
    book.update(uid, Event("Moved", at(2026, 3, 17, 12), at(2026, 3, 17, 13)), third.original)
    assert [(o.title, o.start.day) for o in march(book)] == [
        ("Standup", 2), ("Moved", 17), ("Standup", 23), ("Standup", 30)]
    # Moving the whole series keeps both changes.
    main = book.find(uid)
    book.update(uid, replace(main, start=main.start + timedelta(hours=1), end=main.end + timedelta(hours=1)))
    assert [(o.title, o.start.day, o.start.hour) for o in march(book)] == [
        ("Standup", 2, 10), ("Moved", 17, 12), ("Standup", 23, 10), ("Standup", 30, 10)]
    book.delete(uid, FOLLOWING, march(book)[2].original)
    assert [o.start.day for o in march(book)] == [2, 17]
    book.delete(uid, ALL)
    assert march(book) == [] and book.find(uid) is None
    with pytest.raises(BookError):
        book.delete(uid)


def test_all_day_events():
    book = Book()
    uid = book.add(Event("Rome", date(2026, 3, 30), date(2026, 4, 2)))
    [item] = march(book)
    assert item.all_day and item.last_day == date(2026, 4, 1)
    assert book.between(date(2026, 4, 2), date(2026, 4, 3)) == []
    assert book.between(date(2026, 4, 1), date(2026, 4, 2)) == [item]
    book.update(uid, Event("Rome", date(2026, 3, 30), date(2026, 3, 31), rrule="FREQ=DAILY"))
    book.delete(uid, FOLLOWING, date(2026, 4, 1))
    assert len(book.between(date(2026, 3, 1), date(2026, 5, 1))) == 2


def test_damaged_file_is_never_replaced():
    path = config.CONFIG_DIR / "calendar.ics"
    path.parent.mkdir(parents=True)
    path.write_text("BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VCAL")
    before = path.read_bytes()
    with pytest.raises(BookError):
        Book().add(Event("x", date(2026, 1, 1), date(2026, 1, 2)))
    with pytest.raises(BookError):
        march(Book())
    assert path.read_bytes() == before


def test_failed_save_keeps_the_old_file(monkeypatch):
    book = Book()
    standup(book)
    before = (config.CONFIG_DIR / "calendar.ics").read_bytes()

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(BookError, match="disk full"):
        standup(book)
    assert (config.CONFIG_DIR / "calendar.ics").read_bytes() == before
    assert not list(config.CONFIG_DIR.glob(".*tmp"))


def test_changes_by_other_programs_are_kept():
    book = Book()
    path = config.CONFIG_DIR / "calendar.ics"
    path.parent.mkdir(parents=True)
    path.write_text(ics(*vevent("DTSTART:20260310T090000", "SUMMARY:Mine", "X-COLOR:red", "CATEGORIES:A,B")))
    [item] = march(book)
    assert item.start == at(2026, 3, 10, 9)  # no zone means local time
    book.update("1", replace(book.find("1"), title="Ours"))
    text = path.read_text()
    assert "X-COLOR:red" in text and "CATEGORIES:A,B" in text and "SUMMARY:Ours" in text


def test_hostile_and_broken_events_are_contained():
    source = events.Source(Calendar.from_ical(ics(
        *vevent("DTSTART:20260310T090000Z", "RRULE:FREQ=SECONDLY", "SUMMARY:bomb", uid="a"),
        *vevent("DTSTART:20260310T090000Z", "RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30", uid="b"),
        *vevent("DTSTART:garbage", uid="c"),
        *vevent("SUMMARY:no start", uid="d"),
        *vevent("DTSTART:20260311T090000Z", "DTEND:20260310T090000Z", "SUMMARY:\x1b[31mbackwards", uid="e"),
        *vevent("DTSTART:20260312T090000Z", "STATUS:CANCELLED", uid="f"),
    )))
    found = source.between(date(2026, 3, 1), date(2026, 4, 1))
    assert {o.uid for o in found} >= {"a", "e"} and not {o.uid for o in found} & {"c", "d", "f"}
    assert len(found) <= 3 and all("\x1b" not in o.title for o in found)


def test_other_time_zones():
    source = events.Source(Calendar.from_ical(ics(
        *vevent("DTSTART;TZID=Eastern Standard Time:20260310T090000", "SUMMARY:outlook", uid="a"),
        *vevent("DTSTART;TZID=Asia/Tokyo:20260311T080000", "DURATION:PT1H", "SUMMARY:tokyo", uid="b"),
    )))
    found = {o.title: o for o in source.between(date(2026, 3, 1), date(2026, 4, 1))}
    assert found["outlook"].start == at(2026, 3, 10, 9)
    assert found["tokyo"].first_day == date(2026, 3, 10) and found["tokyo"].start.hour == 19


def test_heat_counts_overlaps_once():
    book, day = Book(), date(2026, 3, 10)
    assert heat([], day) == 0
    for start, end in ((9, 11), (10, 12), (13, 14)):
        book.add(Event("x", at(2026, 3, 10, start), at(2026, 3, 10, end)))
    items = book.between(day, day + events.DAY)
    assert busy_minutes(items, day) == 240 and heat(items, day) == 3
    book.add(Event("late", at(2026, 3, 11, 22), at(2026, 3, 12, 2)))
    items = book.between(date(2026, 3, 11), date(2026, 3, 13))
    assert busy_minutes(items, date(2026, 3, 11)) == 120 == busy_minutes(items, date(2026, 3, 12))


# --- words ---


def test_words():
    today = NOW.date()
    assert words.when(at(2027, 1, 1, 13), at(2027, 1, 1, 14, 30), today) == "Fri 1 Jan 2027, 13:00–14:30"
    assert words.repeats("FREQ=WEEKLY;BYDAY=MO,WE,FR;UNTIL=20270304T045959Z", today) == (
        "every Monday, Wednesday and Friday until Wed 3 Mar 2027")
    assert words.repeats("FREQ=MONTHLY;BYDAY=-1FR", today) == "every month on the last Friday"
    assert words.repeats(words.WEEKDAYS, today) == "every weekday"
    assert words.distance(NOW + timedelta(minutes=24, seconds=30), NOW) == "in 25 min"
    assert words.distance(at(2026, 12, 31, 1), NOW) == "tomorrow"
    assert words.titled("Lunch with Sam").endswith(" Lunch with Sam") and words.icon("Blunch") == ""


def test_rules_are_made_to_fit():
    tuesday = date(2026, 3, 10)
    assert words.fit("FREQ=WEEKLY;BYDAY=MO", tuesday) == ("FREQ=WEEKLY;BYDAY=TU", timedelta())
    assert words.fit("FREQ=WEEKLY;BYDAY=TH,FR", tuesday)[1] == timedelta(days=2)
    rule, _ = words.fit("FREQ=DAILY;UNTIL=20260320", at(2026, 3, 10, 9))
    assert rule == "FREQ=DAILY;UNTIL=20260321T035959Z"
    assert words.fit("FREQ=DAILY;UNTIL=20260320T120000Z", tuesday)[0] == "FREQ=DAILY;UNTIL=20260320"


# --- subscriptions ---


class Response(io.BytesIO):
    pass


GOOD = ics(*vevent("DTSTART:20260310T090000Z", "DTEND:20260310T100000Z", "SUMMARY:Theirs")).encode()


@pytest.fixture
def server(monkeypatch):
    state = {"data": GOOD, "asked": []}

    def fake(address):
        state["asked"].append(address)
        if isinstance(state["data"], Exception):
            raise state["data"]
        return Response(state["data"])

    monkeypatch.setattr(feeds, "_open", fake)
    return state


def test_subscription_keeps_its_address_secret(server):
    feed, in_keyring = feeds.subscribe("Work", SECRET.replace("https", "webcal"))
    assert in_keyring and server["asked"] == [SECRET]
    assert keyring.get_password("gmail-tui", f"calendar:{feed.id}") == SECRET
    for path in config.CONFIG_DIR.rglob("*"):
        if path.is_file():
            assert "hush" not in path.read_text() and path.stat().st_mode & 0o777 == 0o600
    [item] = march(Book())
    assert item.title == "Theirs" and item.feed == "Work"
    feeds.unsubscribe(feed)
    assert keyring.get_password("gmail-tui", f"calendar:{feed.id}") is None
    assert feeds.load_feeds() == [] and march(Book()) == [] and not feeds.cache_path(feed).exists()


@pytest.mark.parametrize("answer", [
    HTTPError(SECRET, 404, f"no {SECRET}", {}, None), URLError(f"bad {SECRET}"),
    URLError(ssl.SSLError(SECRET)), ValueError(SECRET), RuntimeError(SECRET), TimeoutError(SECRET),
    b"<html>Sign in</html>", b"BEGIN:VCALENDAR\r\nnope", b"BEGIN:VCALENDAR" + b"x" * (feeds.MAX_BYTES + 1),
])
def test_failed_refresh_keeps_the_copy_and_the_secret(server, answer):
    feed, _ = feeds.subscribe("Work", SECRET)
    server["data"] = answer
    with pytest.raises(feeds.FeedError) as caught:
        feeds.refresh(feed)
    assert "hush" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert feeds.cache_path(feed).read_bytes() == GOOD


@pytest.mark.parametrize("address", [
    "http://x.example.com/a", "file:///etc/passwd", "https://", "x", "https://a b.example.com",
    "https://me:pw@x.example.com/", "https://x.example.com/\n", "https://x.example.com:nope/",
])
def test_unsafe_addresses(address):
    if address.endswith("\n"):
        assert feeds.check_address(address) == address.strip()
        return
    with pytest.raises(feeds.FeedError):
        feeds.check_address(address)


def test_redirects_stay_secure():
    with pytest.raises(feeds.FeedError):
        feeds._HttpsOnly().redirect_request(Request(SECRET), None, 302, "", {}, "http://x.example.com/")


def test_own_copy_wins_over_the_subscription(server):
    feeds.subscribe("Work", SECRET)
    book = Book()
    invite = invites.read(ics(*vevent("DTSTART:20260310T090000Z", "SUMMARY:Mine")))
    book.put(invite.components, invite.zones, 10)
    assert [o.title for o in march(book)] == ["Mine"]


# --- invitations ---

INVITE = ics(
    "BEGIN:VTIMEZONE", "TZID:Custom", "BEGIN:STANDARD", "DTSTART:19700101T000000",
    "TZOFFSETFROM:+0300", "TZOFFSETTO:+0300", "END:STANDARD", "END:VTIMEZONE",
    *vevent(
        "DTSTART;TZID=Custom:20260310T180000", "DTEND;TZID=Custom:20260310T190000", "SUMMARY:Плaн\\, big",
        "ORGANIZER;CN=Olga:mailto:olga@example.com", "SEQUENCE:2",
        "ATTENDEE;PARTSTAT=NEEDS-ACTION;CN=Me:MAILTO:first.last+x@gmail.com",
        "ATTENDEE;PARTSTAT=ACCEPTED:mailto:other@example.com",
        "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT1H", "END:VALARM", uid="inv",
    ), method="REQUEST",
)
ME = Account("firstlast@gmail.com", "gmail", name="First Last")


def mail(text=INVITE):
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = "olga@example.com", ME.email, "Invitation"
    message.set_content("You are invited")
    message.add_alternative(text, subtype="calendar", params={"method": "REQUEST"})
    return Email.from_bytes(message.as_bytes(), 1)


def test_reply_to_an_invitation():
    item = mail()
    assert item.body == "You are invited" and item.attachments == []
    invite = invites.find([Email(), item])
    assert invite.method == "REQUEST" and invite.organizer.label == "Olga <olga@example.com>"
    assert localized(invite) == at(2026, 3, 10, 11)
    message = invites.reply(invite, ME, "TENTATIVE")
    parsed = Email.from_bytes(message.as_bytes(policy=email.policy.SMTP))
    assert parsed.to == "olga@example.com" and parsed.subject == "Maybe: Плaн, big"
    [part] = [p for p in message.walk() if p.get_content_type() == "text/calendar"]
    assert part.get_param("method") == "REPLY"
    answer = Calendar.from_ical(parsed.calendars[0])
    [event] = answer.walk("VEVENT")
    assert answer["METHOD"] == "REPLY" and event["UID"] == "inv" and event["SEQUENCE"] == 2
    assert str(event["ATTENDEE"]) == "mailto:first.last+x@gmail.com"  # as invited, and nobody else
    assert event["ATTENDEE"].params["PARTSTAT"] == "TENTATIVE"
    assert event.start.astimezone(UTC) == datetime(2026, 3, 10, 15, tzinfo=UTC)


def localized(invite):
    return events.localize(invite.event.start)


def test_store_an_answer():
    book, invite = Book(), invites.read(INVITE)
    book.put(invites.answered(invite, ME.email, "TENTATIVE"), invite.zones, 10)
    [item] = march(book)
    assert item.tentative and item.remind == 10 and item.start == at(2026, 3, 10, 11)
    book.put(invites.answered(invite, ME.email, "ACCEPTED"), invite.zones, 10)
    [item] = march(book)
    assert not item.tentative
    assert invites.me(invites.Invite("", None, 0, None, [
        invites._person(a) for a in book.components("inv")[0]["ATTENDEE"]]), ME.email).status == "ACCEPTED"


def test_one_changed_occurrence_of_a_series():
    book = Book()
    uid = standup(book)
    invite = invites.read(ics(*vevent(
        "RECURRENCE-ID;TZID=America/New_York:20260309T093000", "DTSTART;TZID=America/New_York:20260309T150000",
        "SUMMARY:Later", uid=uid), method="REQUEST"))
    assert invite.one_of_series
    for _ in range(2):
        book.put(invite.components, invite.zones, None)
    assert [(o.title, o.start.hour) for o in march(book)][:3] == [("Standup", 9), ("Later", 15), ("Standup", 9)]


@pytest.mark.parametrize("text", [
    "", "junk", ics(), ics(*vevent("SUMMARY:no date")), "x" * (invites.MAX_SIZE + 1),
    ics("BEGIN:VEVENT", "DTSTART:20260310T090000Z", "END:VEVENT"),
])
def test_unusable_invitations(text):
    assert invites.read(text) is None


def test_organizer_cannot_add_recipients():
    text = INVITE.replace("mailto:olga@example.com", "mailto:olga@example.com,victim@example.com")
    invite = invites.read(text)
    assert invite.organizer is None
    with pytest.raises(ValueError):
        invites.reply(invite, ME, "ACCEPTED")
