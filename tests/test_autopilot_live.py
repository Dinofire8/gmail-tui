"""Mail rules and the Daily Edition against a real IMAP server. See test_live_imap.py for how to run one."""

import imaplib
import time
import uuid
from datetime import datetime

import pytest

from gmail_tui import autopilot, edition
from gmail_tui.accounts import Account
from gmail_tui.autopilot import Rule
from gmail_tui.autopilot_run import InboxMail, run_rules, undo

from test_live_imap import SERVER, LocalClient

pytestmark = pytest.mark.skipif(not SERVER, reason="GMAIL_TUI_TEST_IMAP not set")


@pytest.fixture
def mail():
    client = LocalClient(Account(f"{uuid.uuid4().hex}@yahoo.com", "yahoo"), "secret")
    conn = client._connect()
    for name in ("Trash", "Archive", "Two Words"):
        conn.create(f'"{name}"')
    yield InboxMail(client)
    client.close()


def deliver(mail, subject, flags=None):
    mail.client._connect().append("INBOX", flags, None, (
        f"From: Shop <deals@shop.example.com>\r\nTo: me@example.com\r\nSubject: {subject}\r\n"
        f"List-Id: <deals.example.com>\r\nMessage-ID: <{subject}@example.com>\r\n\r\nhello\r\n"
    ).encode())


def subjects(mail, folder):
    return sorted(m.subject for m in mail.client.list_messages(folder, 50)[0])


@pytest.mark.parametrize("move, folder, where", [
    ("archive", "", "Archive"), ("trash", "", "Trash"), ("folder", "Two Words", "Two Words"),
])
@pytest.mark.parametrize("plain", [False, True])
def test_rule_and_undo(mail, move, folder, where, plain):
    address = mail.client.account.email
    if plain:
        mail.client._connect().capabilities = ("IMAP4REV1",)  # no MOVE and no UIDPLUS
    deliver(mail, "old")
    with autopilot.changing(address, create=True) as book:
        book.put(Rule(senders=["*@shop.example.com"], lists=True, mark_read=True, move=move,
                      folder=folder, label=folder, on=True, since=int(time.time()) - 5))
    run_rules(mail)
    deliver(mail, "new")
    deliver(mail, "starred", "(\\Flagged)")
    report = run_rules(mail)
    assert not report.errors and [e.subject for e in report.done[0].items] == ["new"]
    assert subjects(mail, where) == ["new"]
    assert not mail.client.list_messages(where, 5)[0][0].unread

    assert undo(mail, report.done[0].id) == (1, [])
    # Without UIDPLUS the original is still there, marked as deleted.
    back = max((m for m in mail.client.list_messages("INBOX", 50)[0] if m.subject == "new"), key=lambda m: m.uid)
    assert back.unread
    assert not run_rules(mail).done
    if not plain:
        assert subjects(mail, where) == []
        assert subjects(mail, "INBOX") == ["new", "old", "starred"]


def test_front_page_finds_this_day(mail):
    now = datetime.now()
    then = datetime.combine(edition.anniversaries(now.date())[0][1], datetime.min.time()).replace(hour=12)
    conn = mail.client._connect()
    conn.append("Archive", None, imaplib.Time2Internaldate(then.astimezone()), (
        b"From: Ann <ann@example.org>\r\nTo: me@example.com\r\nSubject: The boat trip\r\n\r\nhello\r\n"
    ))
    deliver(mail, "issue")
    paper = edition.build(mail.client, now.timestamp())
    assert [s.title for s in paper.past] == ["The boat trip"]
    assert paper.briefs[0].title == "issue" and paper.briefs[0].text == "hello"
    assert all(m.unread for m in mail.client.list_messages("INBOX", 5)[0])
