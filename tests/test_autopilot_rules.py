from datetime import datetime, timedelta

import pytest

from gmail_tui import accounts, autopilot, localdata
from gmail_tui.accounts import Account
from gmail_tui.autopilot import Entry, Item, Rule, Run, address_matches, matches, plan
from gmail_tui.client import Folder
from gmail_tui.models import Summary
from gmail_tui.rule_text import Known, NotUnderstood, names_of, read_age, read_rule, write_rule
from gmail_tui.people import Person

ME = "me@example.com"
DAY = 86400
NOW = datetime(2026, 5, 20, 12)
KNOWN = Known(ME, names_of({
    p.address: p for p in (
        Person("ann@example.org", "Ann Lee", nickname="boss"),
        Person("sam@example.org", "Sam"), Person("sam@example.net", "Sam"),
    )
}), [
    Folder("INBOX", "Inbox", "inbox"), Folder("Trash", "Trash", "trash"),
    Folder("Archive", "Archive", "archive"), Folder("Work", "Work"),
    Folder("Bills and Tax", "Bills and Tax"),
])


def item(sender="Ann <ann@example.org>", subject="hi", to=ME, days=0, cc="", key="t", **flags):
    return Item(Summary(1, sender, to, subject, NOW - timedelta(days=days), key, **flags), "<1@x>", cc)


def hits(rule, message):
    return matches(rule, message, NOW.timestamp())


@pytest.mark.parametrize("text, expected", [
    ("newsletters from *@example.com older than 7 days → archive",
     Rule(lists=True, senders=["*@example.com"], older=7 * DAY, move="archive")),
    ("from my boss → star", Rule(senders=["ann@example.org"], star=True)),
    ("from Ann Lee -> star", Rule(senders=["ann@example.org"], star=True)),
    ("archive newsletters from example.com older than a week",
     Rule(lists=True, senders=["*@example.com"], older=7 * DAY, move="archive")),
    ("mail from a@example.com, b@example.com or @example.net then mark as read and archive it",
     Rule(senders=["a@example.com", "b@example.com", "*@example.net"], mark_read=True, move="archive")),
    ("subject contains invoice or “tax → return” => move to Bills and Tax",
     Rule(subject_has=["invoice", "tax → return"], move="folder", folder="Bills and Tax",
          label="Bills and Tax")),
    ("with invoice in the subject → move to the Work folder and mark read",
     Rule(subject_has=["invoice"], move="folder", folder="Work", label="Work", mark_read=True)),
    ("unread mail to me about lunch → star", Rule(unread=True, recipients=[ME], subject_has=["lunch"], star=True)),
    ("delete newsletters I haven't read older than 2 months",
     Rule(lists=True, unread=True, older=60 * DAY, move="trash")),
    ("from contains “deals” → trash", Rule(sender_has=["deals"], move="trash")),
    ("mark newsletters from *@*.example.com as read and archive them",
     Rule(lists=True, senders=["*@*.example.com"], mark_read=True, move="archive")),
    ("move mail from sam@example.org to Work",
     Rule(senders=["sam@example.org"], move="folder", folder="Work", label="Work")),
    ("newsletters should be archived.", Rule(lists=True, move="archive")),
    ("read newsletters more than 3 days old → archive",
     Rule(lists=True, unread=False, older=3 * DAY, move="archive")),
])
def test_sentences(text, expected):
    rule = read_rule(text, KNOWN)
    assert rule.same_as(expected), rule
    assert read_rule(write_rule(rule), KNOWN).same_as(rule), write_rule(rule)


@pytest.mark.parametrize("text, hint", [
    ("", "which mail"),
    ("everything → trash", "all mail"),
    ("from ann@example.org", "what to do"),
    ("from Sam → star", "2 people"),
    ("from the plumber → star", "Who is"),
    ("newsletters not from ann@example.org → archive", "Exceptions"),
    ("newsletters except example.com → archive", "Exceptions"),
    ("newsletters from example.com purple → archive", "purple"),
    ("newsletters or unread → archive", "two rules"),
    ("newsletters → explode", "explode"),
    ("newsletters → archive tomorrow", "tomorrow"),
    ("newsletters → move to Nowhere", "no folder"),
    ("newsletters → move to Inbox", "can't move"),
    ("newsletters → star and archive", "never moved"),
    ("newsletters → archive and trash", "one place"),
    ("from a@example.com from b@example.com → star", "twice"),
    ("newsletters older than soon → archive", "older"),
    ("newsletters older than 0 days → archive", "age"),
])
def test_unclear_sentences_are_refused(text, hint):
    with pytest.raises(NotUnderstood, match=hint):
        read_rule(text, KNOWN)


def test_age():
    assert read_age("2 weeks") == 14 * DAY and read_age("") == 0
    for bad in ("soon", "0 days", "7"):
        with pytest.raises(NotUnderstood):
            read_age(bad)


def test_addresses_are_compared_whole():
    assert address_matches("ann@example.org", "ANN@Example.org")
    assert not address_matches("ann@example.org", "joann@example.org")
    assert not address_matches("ann@example.org", "ann@example.org.evil.example")
    assert address_matches("*@example.com", "x@example.com")
    assert not address_matches("*@example.com", "x@mail.example.com")
    assert not address_matches("*@example.com", "x@notexample.com")
    assert address_matches("*@*.example.com", "x@mail.example.com")
    assert not address_matches("*@*.example.com", "x@example.com")


def test_a_name_that_looks_like_an_address_doesnt_match():
    rule = Rule(senders=["ann@example.org"], star=True)
    assert hits(rule, item())
    assert not hits(rule, item('"ann@example.org" <evil@example.net>'))
    assert not hits(rule, item(""))
    assert hits(Rule(sender_has=["ann@"], star=True), item('"ann@example.org" <evil@example.net>'))


def test_conditions_must_all_hold():
    rule = Rule(lists=True, unread=True, older=7 * DAY, subject_has=["SALE"], move="archive")
    good = dict(subject="big sale", days=8, bulk=True, unread=True)
    assert hits(rule, item(**good))
    for change in ({"days": 6}, {"bulk": False}, {"unread": False}, {"subject": "hi"}):
        assert not hits(rule, item(**good | change))
    to = Rule(recipients=["team@example.com"], star=True)
    assert hits(to, item(cc="Team <team@example.com>")) and not hits(to, item())
    assert not hits(Rule(move="trash"), item())


def test_starred_mail_and_its_conversation_stay():
    archive = Rule(senders=["ann@example.org"], move="archive")
    mail = [item(key="a", starred=True), item(key="a"), item(key="b")]
    found = plan(archive, mail, NOW.timestamp())
    assert [i.summary.thread_key for i in found.items] == ["b"] and found.starred == 2
    read = Rule(senders=["ann@example.org"], mark_read=True)
    assert not plan(read, mail, NOW.timestamp()).items  # nothing left to do


def test_book_is_private_and_goes_with_the_account():
    accounts.save_active(Account(ME, "yahoo"))
    rule = Rule(senders=["ann@example.org"], star=True)
    with autopilot.changing(ME, create=True) as book:
        book.put(rule)
        book.record(Run(rule.id, "x", autopilot.ON, 5, [Entry("Ann", "hi", 1, "k")]))
    path = localdata.path_for("autopilot", ME)
    assert path.stat().st_mode & 0o777 == 0o600
    again = autopilot.load(ME)
    assert again.rules == [rule] and again.log[0].items[0].subject == "hi"
    accounts.remove_account(ME)
    assert not list(path.parent.glob("autopilot*"))
    with autopilot.changing(ME) as book:  # a run that was still busy
        book.put(rule)
    assert not path.exists()


def test_practice_doesnt_push_out_what_can_be_undone():
    book, entry = autopilot.Book(), Entry("Ann", "hi", 1, "k")
    book.record(Run("a", "x", autopilot.ON, 5, [entry]))
    for _ in range(5):
        book.record(Run("a", "x", autopilot.PRACTICE, 6, [entry] * 100))
    assert [(r.kind, len(r.items)) for r in book.log] == [("practice", 300), ("on", 1)]


def test_only_one_copy_runs_at_a_time():
    with autopilot.running(ME) as first, autopilot.running(ME) as second:
        assert first and not second
