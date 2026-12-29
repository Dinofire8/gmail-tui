"""The bulk operations against a real IMAP server. See test_live_imap.py."""

import threading

import pytest

from gmail_tui import insights
from test_live_imap import SERVER, client  # noqa: F401

pytestmark = pytest.mark.skipif(not SERVER, reason="GMAIL_TUI_TEST_IMAP not set")


def test_find_and_move_a_sender(client):
    client._connect().append("INBOX", None, None, (
        b"From: \"p1@x.com\" <xp1@x.com>\r\nSubject: not p1\r\nMessage-ID: <9@x>\r\n"
        b"List-Unsubscribe: <https://example.com/u>\r\nList-Unsubscribe-Post: List-Unsubscribe=One-Click\r\n\r\nx\r\n"
    ))
    uids, starred, validity = client.find_from("INBOX", "p1@x.com")
    assert len(uids) == 1 and not starred
    client.move_batch("INBOX", uids, validity, "trash")
    assert client.find_from("INBOX", "p1@x.com")[0] == []
    assert len(client.find_from("Trash", "p1@x.com")[0]) == 1
    [other] = client.find_from("INBOX", "xp1@x.com")[0]
    assert client.header("INBOX", other, "LIST-UNSUBSCRIBE-POST") == "List-Unsubscribe=One-Click"
    assert client.header("INBOX", other, "X-MISSING") == ""


def test_scan(client, monkeypatch):
    monkeypatch.setattr(insights, "PAGE", 2)
    scan = insights.scan_mailbox(client, 2000, lambda *_: None, threading.Event())
    assert len(scan.received) == 5 and not scan.since
