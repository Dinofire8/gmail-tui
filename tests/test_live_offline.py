"""Saved mail against a real IMAP server. See test_live_imap.py for how to run it."""

import pytest
from test_live_imap import client, pytestmark, subjects  # noqa: F401

from gmail_tui.client import MailError
from gmail_tui.offline import CachedClient
from gmail_tui.search import parse
from gmail_tui.store import open_store


@pytest.fixture
def cached(client):  # noqa: F811
    return CachedClient(client, open_store(client.account.email))


def test_saved_then_offline(cached, monkeypatch):
    listed, _ = cached.list_messages("INBOX", 10)
    uid = next(m.uid for m in listed if m.subject == "number 3")
    assert 0 < cached.thread_size("INBOX", [uid], "") < 1000
    cached.read_thread("INBOX", [uid], "<3@x>")

    def unreachable():
        raise OSError("no network")

    connect = cached.inner._open_imap
    monkeypatch.setattr(cached.inner, "_open_imap", unreachable)
    cached.inner._drop()
    assert cached.list_messages("INBOX", 10)[0] == sorted(listed, key=lambda m: -m.uid)
    assert cached.offline
    assert cached.read_thread("INBOX", [uid], "<3@x>")[0][0].body == "body 3 café"
    with pytest.raises(MailError, match="nothing was changed"):
        cached.move("INBOX", [uid], "", "trash")
    monkeypatch.setattr(cached.inner, "_open_imap", connect)
    cached.move("INBOX", [uid], "", "trash")
    assert not cached.offline and len(cached.saved_list("INBOX", 10)[0]) == 4


def test_fetch_ahead(cached):
    cached.list_messages("INBOX", 10)
    while cached.has_ahead:
        cached.fetch_next()
    assert cached.store.counts() == (5, 5)
    assert all(m.unread for m in cached.list_messages("INBOX", 10)[0])


@pytest.mark.parametrize("text, expected", [
    ("from:p3", ["number 3"]), ("subject:number café body 2", ["number 2"]),
    ("café from:naïve", []), ("subject:number is:unread", [f"number {i}" for i in range(1, 6)]), ("is:starred", []),
    ("after:yesterday from:p1", ["number 1"]), ("before:2020 number", []), ('"zz \\"', []),
])
def test_search_keys(cached, text, expected):
    hits, _ = cached.search_server(parse(text))
    assert subjects([h.summary for h in hits]) == expected


def test_recreated_folder_refuses_saved_uids(cached):
    conn = cached.inner._connect()
    cached.list_messages("Two Words", 10)
    conn.append('"Two Words"', None, None, b"Subject: old\r\n\r\nold")
    [old], _ = cached.list_messages("Two Words", 10)
    conn.unselect()
    conn.delete('"Two Words"')
    conn.create('"Two Words"')
    conn.append('"Two Words"', None, None, b"Subject: new\r\n\r\nnew")
    cached.inner._selected = None
    cached.inner._validity.clear()  # as after a restart
    assert cached.saved_list("Two Words", 10)[0][0].subject == "old"
    with pytest.raises(MailError, match="changed on the server"):
        cached.read_thread("Two Words", [old.uid], "x")
    assert subjects(cached.list_messages("Two Words", 10)[0]) == ["new"]
    assert subjects(cached.saved_list("Two Words", 10)[0]) == ["new"]
