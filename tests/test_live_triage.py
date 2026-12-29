"""Needs the server described in test_live_imap.py."""

import time

import pytest
from test_live_imap import SERVER, client, subjects  # noqa: F401

from gmail_tui.later import SNOOZE, WAITING, Item, look_up

pytestmark = pytest.mark.skipif(not SERVER, reason="GMAIL_TUI_TEST_IMAP not set")


def test_find_thread(client):  # noqa: F811
    assert subjects(client.find_thread("INBOX", "<1@x>")) == ["number 1", "number 5"]
    assert subjects(client.find_thread("INBOX", "<5@x>")) == []  # it belongs to <1@x>
    assert client.find_thread("INBOX", '<"quo\\ted"@x>') == []
    assert client.find_thread("Two Words", "<1@x>") == []


def test_sees_new_mail_in_an_open_folder(client):  # noqa: F811
    waiting = Item(client.account.email, WAITING, "<2@x>", "P2", "number 2", time.time(), 0)
    assert len(look_up(client, waiting)[0][1]) == 1
    other = type(client)(client.account, "secret")
    other._connect().append(
        "INBOX", None, None,
        b"From: p2@example.com\r\nSubject: late\r\nMessage-ID: <6@x>\r\nReferences: <2@x>\r\n\r\nhi\r\n",
    )
    other.close()
    folder, messages = look_up(client, waiting)[0]
    assert folder == "INBOX" and subjects(messages) == ["late", "number 2"]
    client.move("INBOX", [m.uid for m in messages], "", "archive")
    assert look_up(client, waiting)[0][0] == "Archive"
    waiting.kind = SNOOZE
    assert look_up(client, waiting) == []
