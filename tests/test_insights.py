import stat
import threading
from collections import Counter
from datetime import date

import pytest

from gmail_tui import accounts, insights, localdata, people
from gmail_tui.accounts import Account
from gmail_tui.client import MailClient, MailError
from gmail_tui.insights import DAY, Record
from gmail_tui.models import Summary, parse_sender
from gmail_tui.tui import charts
from gmail_tui.tui.suggest import AddressSuggester

from fake_mailbox import ME, NOW, Mailbox, scan

ACCOUNT = Account(ME, "yahoo")
NOW_S = NOW.timestamp()


@pytest.fixture
def box():
    return Mailbox(ACCOUNT)


def record(days_ago, sent=False, address="ann@example.org", thread="t", **kwargs):
    return Record("INBOX", 1, int(NOW_S - days_ago * DAY), sent, address, kwargs.pop("name", "Ann"),
                  [], "hi", thread, **kwargs)


def test_summary_marks_lists():
    def summary(headers):
        return Summary.from_headers(1, headers.encode(), set(), NOW, None)
    listed = summary("From: a@example.com\r\nList-Unsubscribe: <https://example.com/a>,\r\n <mailto:u@example.com>\r\n\r\n")
    assert listed.bulk and listed.list_unsubscribe == "<https://example.com/a>, <mailto:u@example.com>"
    assert summary("From: a@example.com\r\nPrecedence: Bulk\r\n\r\n").bulk
    plain = summary("From: a@example.com\r\n\r\n")
    assert not plain.bulk and plain.list_unsubscribe == ""


def test_parse_sender_takes_brackets():
    assert parse_sender("News [beta] <n@example.com>") == ("News [beta]", "n@example.com")
    assert parse_sender('"Lee, Ann" <a@example.com>') == ("Lee, Ann", "a@example.com")
    assert parse_sender("nobody") == ("", "nobody")


def test_scan_reads_everything_once(box, monkeypatch):
    monkeypatch.setattr(insights, "PAGE", 7)
    box.add("INBOX", f"Me <{ME}>", "x@example.com", "a draft", NOW)  # All Mail holds these
    result = scan(box)
    total = sum(len(m) for name, m in box.mail.items() if name != "Trash") - 1
    assert len(result.records) == total and not result.since
    assert [r.when for r in result.records] == sorted((r.when for r in result.records), reverse=True)
    assert result.lists["deals@shop.example.com"][2] == "<https://shop.example.com/u?id=1>"


def test_scan_is_bounded_and_can_stop(box):
    result = scan(box, limit=20)
    assert len(result.records) == 60 and result.since
    assert result.since >= min(r.when for r in result.received)
    stopped = threading.Event()
    seen = []

    def progress(folder, count):
        seen.append((folder, count))
        stopped.set()

    partial = insights.scan_mailbox(box, 5000, progress, stopped)
    assert len(seen) == 1 and len(partial.records) == insights.PAGE


def test_scan_is_stored_privately(box):
    result = scan(box)
    insights.save(ME, result)
    assert insights.load(ME) == result
    path = localdata.path_for("scan", ME)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert "@" not in path.name and not list(path.parent.glob("*.tmp"))
    uid = result.records[0].uid
    insights.drop(ME, result.records[0].folder, [uid])
    assert len(insights.load(ME).records) == len(result.records) - 1
    for broken in ("{", "[]", '{"records": [[1]]}'):
        path.write_text(broken)
        assert insights.load(ME) is None


def test_removing_an_account_deletes_its_scan(box):
    accounts.save_active(ACCOUNT)
    insights.save(ME, scan(box))
    accounts.remove_account(ME)
    assert insights.load(ME) is None


def test_reply_times():
    records = [
        record(5), record(4.5, sent=True), record(4, address="ann@example.org"),
        record(90, thread="old"), record(20, sent=True, thread="old"),
    ]
    yours, theirs = insights.reply_times(records)
    assert yours == {"ann@example.org": [DAY // 2]}
    assert theirs == {"ann@example.org": [DAY // 2]}
    assert insights.median_reply({}) is None


def test_clutter_puts_ignored_first(box):
    names = [s.name for s in insights.clutter(scan(box).records)]
    assert names[0] == "Daily Deals" and names[-1] == "The Weekly Read"
    assert "Ann Lee" not in names


def test_observations(box):
    notes = insights.observations(scan(box), ["Fitness Club"], NOW_S)
    assert notes[0] == "You unsubscribed from Fitness Club, but the mail keeps coming."
    assert any("Daily Deals has sent" in note for note in notes)
    assert insights.observations(insights.Scan(), [], NOW_S) == ["No received mail was found."]
    assert insights.observations(insights.Scan([record(0)]), [], NOW_S)


@pytest.mark.parametrize("seconds,text", [
    (20, "under a minute"), (90, "2 minutes"), (3600, "1 hour"), (7300, "2 hours"), (3 * DAY, "3 days"),
])
def test_duration(seconds, text):
    assert insights.duration(seconds) == text


def test_heat_and_sparkline():
    assert [insights.heat_level(n, 8) for n in (0, 1, 4, 8, 90)] == [0, 1, 2, 4, 4]
    assert insights.sparkline([0, 1, 8]) == "·▂█" and insights.sparkline([]) == ""
    months = insights.monthly([record(0), record(800)], NOW_S)
    assert months == [0] * 11 + [1]
    assert charts.bar(1, 1000, 10).strip() == "▏" and charts.bar(5, 5, 10) == "█" * 10
    assert charts.bar(0, 0, 3) == "   "


def test_heatmap_days():
    today = date(2026, 3, 4)
    heat = charts.Heatmap(Counter({today: 2}), today, date(2026, 1, 1), {today: "Ann"})
    assert heat.describe(today) == "Wednesday, March 4: 2 messages, most from Ann"
    assert "not read yet" in heat.describe(date(2025, 12, 31))
    assert "no messages" in heat.describe(date(2026, 1, 2))
    assert heat._day_at(4 + 52, 3) == today and heat._day_at(4 + 52, 4) is None
    assert heat._day_at(0, 0) is None


# --- people ---


def test_people(box):
    everyone = people.collect(scan(box).records)
    assert next(iter(everyone)) == "ann@example.org"
    ann = everyone["ann@example.org"]
    assert ann.human and ann.name == "Ann Lee" and len(ann.received) == len(ann.sent) + 1
    assert not everyone["deals@shop.example.com"].human
    assert ann.matches("lee example") and not ann.matches("bo")


def test_waiting_and_losing_touch(box):
    records = scan(box).records
    everyone = people.collect(records)
    assert {r.address for r in people.waiting(records, everyone, NOW_S)} == {
        "ann@example.org", "cy@example.org"}
    assert [p.name for p in people.losing_touch(everyone, NOW_S)] == ["Bo Berg"]
    answered = [record(1, sent=True, thread="new"), record(3), record(9, sent=True, thread="x")]
    assert not people.waiting(answered, people.collect(answered), NOW_S)


def test_notes_and_private_nickname():
    people.save_note(ME, "ann@example.org", "Annie", "likes tea")
    ann = people.load(ME)["ann@example.org"]
    assert (ann.label, ann.note) == ("Annie", "likes tea") and ann.matches("tea")
    assert not any("Annie" in s for s in people.suggestions({"a": ann}))
    people.save_note(ME, "ann@example.org", "", "")
    assert people.load(ME) == {}


async def test_address_suggester():
    suggest = AddressSuggester({"Ann Lee <ann@example.org>": None, "ann@example.org": None,
                                "bo@example.net": None}).get_suggestion
    assert await suggest("ann l") == "ann lee <ann@example.org>"
    assert await suggest("ann@") == "ann@example.org"
    assert await suggest("ann@example.org, B") == "ann@example.org, Bo@example.net"
    assert await suggest("ann@example.org, ") is None and await suggest("zz") is None


# --- the client's own part ---


class Conn:
    """Just enough of imaplib for find_from and move_batch."""

    capabilities = ("MOVE",)

    def __init__(self):
        self.validity, self.commands = b"7", []

    def select(self, folder):
        return "OK", [b"3"]

    def response(self, name):
        return name, [self.validity]

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "SEARCH":
            return "OK", [b"3 1 2"]
        if command == "FETCH":
            rows = [(1, "", "a@example.com"), (2, "", "aa@example.com"), (3, "\\Flagged", "A@example.com")]
            return "OK", [x for uid, flag, sender in rows for x in (
                (f"{uid} (UID {uid} FLAGS ({flag}) BODY[] {{9}}".encode(), f"From: {sender}\r\n\r\n".encode()), b")")]
        return "OK", [b""]


def test_find_from_is_exact_and_move_checks_the_folder():
    client = MailClient(ACCOUNT, "x")
    client._conn = conn = Conn()
    from gmail_tui.client import Folder
    client._folders = [Folder("Trash", "Trash", "trash")]
    uids, starred, validity = client.find_from("INBOX", "a@example.com")
    assert (uids, starred, validity) == ([1], 1, b"7")
    client.move_batch("INBOX", uids, validity, "trash")
    assert conn.commands[-1] == ("MOVE", "1", '"Trash"')
    conn.validity = b"8"
    count = len(conn.commands)
    with pytest.raises(MailError, match="changed"):
        client.move_batch("INBOX", uids, validity, "trash")
    assert len(conn.commands) == count
