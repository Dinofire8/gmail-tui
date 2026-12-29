import stat
from datetime import date, datetime, timedelta

import pytest

from gmail_tui import accounts, config, later, triage
from gmail_tui.accounts import Account
from gmail_tui.client import Folder, MailClient
from gmail_tui.jsonfile import read_json, write_json
from gmail_tui.lanes import NEWSLETTERS, NOTIFICATIONS, PEOPLE, lane, thread_lane
from gmail_tui.later import DUE, OWED, REPLIED, SNOOZE, WAITING, Later, make_item, settle
from gmail_tui.models import Summary, Thread
from gmail_tui.when import away, exact, parse_when, presets

NOW = datetime(2026, 12, 30, 15, 20)  # a Wednesday
ME = "me@example.com"


@pytest.mark.parametrize("text, expected", [
    ("tonight", "2026-12-30 19:00"),
    ("Tomorrow", "2026-12-31 08:00"),
    ("tomorrow at 2:30pm", "2026-12-31 14:30"),
    ("tomorrow evening", "2026-12-31 19:00"),
    ("9am", "2026-12-31 09:00"),
    ("17:45", "2026-12-30 17:45"),
    ("12am", "2026-12-31 00:00"),
    ("fri", "2027-01-01 08:00"),
    ("wed", "2027-01-06 08:00"),
    ("next friday 3pm", "2027-01-01 15:00"),
    ("this weekend", "2027-01-02 08:00"),
    ("next week", "2027-01-04 08:00"),
    ("next month", "2027-01-01 08:00"),
    ("2h", "2026-12-30 17:20"),
    ("in 45 minutes", "2026-12-30 16:05"),
    ("an hour", "2026-12-30 16:20"),
    ("3 days", "2027-01-02 08:00"),
    ("2w", "2027-01-13 08:00"),
    ("jan 5", "2027-01-05 08:00"),
    ("5 january 10:15", "2027-01-05 10:15"),
    ("2027-02-03 09:00", "2027-02-03 09:00"),
])
def test_parse_when(text, expected):
    assert f"{parse_when(text, NOW):%Y-%m-%d %H:%M}" == expected


@pytest.mark.parametrize("text", [
    "", "soon", "feb 30", "25:00", "13pm", "5", "today 9am", "2020-01-01", "9999 weeks", "ma 5", "0m",
])
def test_parse_when_refuses(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_presets_are_future_and_distinct():
    for hour in range(24 * 7):
        now = NOW + timedelta(hours=hour)
        times = [when for _, when in presets(now)]
        assert times and min(times) > now and len(set(times)) == len(times)


def test_time_words():
    assert exact(datetime(2027, 1, 1, 8), NOW) == "Fri Jan 1 2027, 08:00"
    assert away(NOW + timedelta(hours=2), NOW) == "in 2 hours"
    assert away(NOW - timedelta(days=1), NOW) == "1 day ago"


def summary(uid=1, sender="Ann <ann@example.com>", key="<a@x>", when=NOW, **extra):
    return Summary(uid, sender, ME, "Hello", when, key, **extra)


def test_later_survives_restart_and_new_uids():
    store = Later(pytest.fail)
    store.put(make_item(ME, SNOOZE, Thread("<a@x>", [summary(1)]), 5))
    other = Later(pytest.fail)
    other.put(make_item(ME, WAITING, Thread("<b@x>", [summary(2)]), 5))
    store.drop(store.find(ME, SNOOZE, "<b@x>"))
    store.put(make_item("you@example.com", SNOOZE, Thread("<a@x>", [summary(1)]), 5))
    again = Later(pytest.fail)
    assert len(again.items) == 3
    assert again.find(ME, SNOOZE, later.lasting_key(Thread("<a@x>", [summary(99)])))
    assert stat.S_IMODE((config.CONFIG_DIR / later.FILE).stat().st_mode) == 0o600
    first, second = (later.lasting_key(Thread(f"uid:{n}", [summary(n)])) for n in (1, 7))
    assert first == second and first.startswith("hash:")


def test_removing_an_account_forgets_its_reminders():
    accounts.save_active(Account(ME, "gmail"))
    Later(pytest.fail).put(make_item(ME, SNOOZE, Thread("<a@x>", [summary()]), 5))
    accounts.remove_account(ME)
    assert Later(pytest.fail).items == []


def test_damaged_files_are_kept_aside():
    write_json("later.json", [{"nope": 1}, 3])
    assert Later(pytest.fail).items == []
    (config.CONFIG_DIR / "later.json").write_text("{")
    assert read_json("later.json") is None
    assert (config.CONFIG_DIR / "later.json.bak").exists()


def test_settle():
    store = Later(pytest.fail)
    asked = summary(1, sender=ME)
    asked.to = "Ann <ann@example.com>"
    item = make_item(ME, WAITING, Thread("<a@x>", [asked]), 5)
    assert item.who == "Ann"
    store.put(item)
    mine = summary(2, sender=ME, when=NOW + timedelta(hours=1))
    theirs = summary(3, when=NOW + timedelta(minutes=5))
    assert settle(store, item, [asked, mine]) is None
    assert settle(store, item, [asked, mine, theirs]) is theirs
    assert store.find(ME, WAITING, "<a@x>").state == REPLIED
    owed = make_item(ME, OWED, Thread("<a@x>", [summary()]))
    store.put(owed)
    assert settle(store, owed, [summary(), theirs]) is None
    assert settle(store, owed, [summary(), mine]) is mine
    assert store.all(ME, OWED) == [] and DUE not in [i.state for i in store.items]


@pytest.mark.parametrize("sender, extra, expected", [
    ("Ann <ann@example.com>", {}, PEOPLE),
    ("Norepa <norepa@example.com>", {}, PEOPLE),
    ("News <news@example.com>", {"list_unsubscribe": "<https://example.com>", "bulk": True}, NEWSLETTERS),
    ("Shop <no-reply@example.com>", {"list_unsubscribe": "<https://example.com>"}, NEWSLETTERS),
    ("Forge <notifications@example.com>", {"list_unsubscribe": "<https://example.com>"}, NOTIFICATIONS),
    ("Bank <no-reply@example.com>", {}, NOTIFICATIONS),
    ("Bank <donotreply@example.com>", {}, NOTIFICATIONS),
    ("Cron <ann@example.com>", {"bulk": True}, NOTIFICATIONS),
    ("", {}, PEOPLE),
])
def test_lanes(sender, extra, expected):
    assert lane(summary(sender=sender, **extra)) == expected


def test_person_in_a_thread_wins():
    robot = summary(2, sender="no-reply@example.com")
    assert thread_lane(Thread("k", [robot, summary(1)])) == PEOPLE


def test_bulk_headers():
    def parse(headers):
        return Summary.from_headers(1, headers.encode() + b"\r\n\r\n", set(), NOW, None)

    assert parse("List-Unsubscribe: <https://example.com/u>").list_unsubscribe == "<https://example.com/u>"
    for header in ("List-Id: <x.example.com>", "Precedence: Bulk", "Auto-Submitted: auto-generated"):
        assert parse(header).bulk
    assert not parse("Auto-Submitted: auto-replied").bulk  # out of office, but a person
    assert not parse("Auto-Submitted: no").bulk and not parse("From: a@example.com").bulk


def test_streak_and_record():
    today = date(2026, 12, 30)
    for back, decided in ((0, 3), (0, 2), (1, 1), (3, 4), (2, 0)):
        triage.record(decided, today - timedelta(days=back))
    days = triage.load_days()
    assert days == {"2026-12-30": 5, "2026-12-29": 1, "2026-12-27": 4}
    assert triage.streak(days, today) == 2
    assert triage.streak(days, today + timedelta(days=1)) == 2
    assert triage.streak(days, today + timedelta(days=2)) == 0
    assert triage.sparkline([0, 1, 8]) == "·▂█"
    assert triage.duration(65) == "1m 05s"


def test_without_quote():
    body = "Sounds good.\n\nOn Mon, Dec 28, 2026 at 9:00, Ann\n<ann@example.com> wrote:\n> hi\n>\n> there\n"
    assert triage.without_quote(body) == ("Sounds good.", True)
    assert triage.without_quote("> a\nmy answer") == ("> a\nmy answer", False)
    assert triage.without_quote("> only a quote") == ("> only a quote", False)


class FakeConnection:
    def __init__(self):
        self.calls = []

    def select(self, name):
        return "OK", [b"3"]

    def response(self, name):
        return name, [b"1"]

    def noop(self):
        self.calls.append(("NOOP",))
        return "OK", [b""]

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            return "OK", [b"4 9"]
        head = b'%d (UID %d FLAGS () INTERNALDATE "28-Dec-2026 10:00:00 +0000" BODY[] {9}'
        return "OK", [
            (head % (1, 4), b"Message-ID: <a@x>\r\n\r\n"), b")",
            (head % (2, 9), b"References: <z@x> <a@x>\r\n\r\n"), b")",
        ]


def test_find_thread_by_message_id():
    client = MailClient(Account(ME, "yahoo"), "x")
    client._conn = connection = FakeConnection()
    client._folders = [Folder("INBOX", "Inbox", "inbox")]
    assert [m.uid for m in client.find_thread("INBOX", "<a@x>")] == [4]  # 9 is another thread
    search = next(call for call in connection.calls if call[0] == "SEARCH")
    assert search == (
        "SEARCH", "OR", "OR", "HEADER", "Message-ID", '"<a@x>"',
        "HEADER", "References", '"<a@x>"', "HEADER", "In-Reply-To", '"<a@x>"',
    )
    client._gmail = True
    client.find_thread("INBOX", "123")
    assert ("SEARCH", "X-GM-THRID", "123") in connection.calls
    assert client.find_thread("INBOX", "hash:1") == []
    assert client.find_thread("INBOX", "<é@x>") == []
