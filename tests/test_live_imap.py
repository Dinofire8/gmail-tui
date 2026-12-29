"""Runs against a real IMAP server. Skipped unless one is provided:

podman run -d --rm --name gmail-tui-imap -p 127.0.0.1:31993:31993 \
    -e USER_PASSWORD=secret docker.io/dovecot/dovecot:latest
GMAIL_TUI_TEST_IMAP=127.0.0.1:31993 uv run pytest tests/test_live_imap.py
"""

import imaplib
import os
import ssl
import uuid

import pytest

from gmail_tui import compose
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.client import MailClient

SERVER = os.environ.get("GMAIL_TUI_TEST_IMAP")
pytestmark = pytest.mark.skipif(not SERVER, reason="GMAIL_TUI_TEST_IMAP not set")


class LocalClient(MailClient):
    def _open_imap(self):
        host, port = SERVER.split(":")
        context = ssl._create_unverified_context()  # the container's own certificate
        return imaplib.IMAP4_SSL(host, int(port), ssl_context=context, timeout=10)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    client = LocalClient(Account(f"{uuid.uuid4().hex}@yahoo.com", "yahoo"), "secret")
    conn = client._connect()
    existing = {f.label for f in client.folders()}
    for name in ("Sent", "Trash", "Archive", "Two Words"):
        if name not in existing:
            conn.create(f'"{name}"')
    client._folders = []
    for i in range(1, 6):
        reply = "In-Reply-To: <1@x>\r\n" if i == 5 else ""
        conn.append("INBOX", None, None, (
            f"From: P{i} <p{i}@x.com>\r\nTo: me@x.com\r\nSubject: number {i}\r\n"
            f"Message-ID: <{i}@x>\r\n{reply}Content-Type: text/plain; charset=utf-8\r\n\r\n"
            f"body {i} caf\u00e9\r\n"
        ).encode())
    yield client
    client.close()


def subjects(messages):
    return sorted(m.subject for m in messages)


def test_wrong_password():
    with pytest.raises(AuthError, match="app password"):
        LocalClient(Account("a@yahoo.com", "yahoo"), "nope").check()


def test_paging(client):
    first, more = client.list_messages("INBOX", 2)
    assert subjects(first) == ["number 4", "number 5"] and more
    second, more = client.list_messages("INBOX", 3, offset=2)
    assert subjects(second) == ["number 1", "number 2", "number 3"] and not more
    assert client.list_messages("INBOX", 3, offset=5) == ([], False)
    assert client.list_messages("Two Words", 3) == ([], False)


def test_search(client):
    for query in ("body 3", 'nothing "quoted" \\'):
        found, _ = client.list_messages("INBOX", 10, query=query)
        assert subjects(found) == (["number 3"] if query == "body 3" else [])
    found, _ = client.list_messages("INBOX", 2, query="café")
    assert subjects(found) == ["number 4", "number 5"]


def test_read_and_flags(client):
    messages, _ = client.list_messages("INBOX", 10)
    thread = [m for m in messages if m.thread_key == "<1@x>"]
    assert subjects(thread) == ["number 1", "number 5"]
    uids = [m.uid for m in thread]
    emails, omitted = client.read_thread("INBOX", uids, "<1@x>")
    assert [e.body for e in emails] == ["body 5 café", "body 1 café"] and not omitted
    assert all(m.unread for m in client.list_messages("INBOX", 10)[0])
    client.set_flag("INBOX", uids, "", "\\Seen", True)
    client.set_flag("INBOX", uids, "", "\\Flagged", True)
    after = client.list_messages("INBOX", 10)[0]
    assert {m.uid for m in after if not m.unread} == {m.uid for m in after if m.starred} == set(uids)


@pytest.mark.parametrize("native_move", [True, False])
def test_move(client, native_move):
    if not native_move:
        client._conn.capabilities = tuple(c for c in client._conn.capabilities if c != "MOVE")
    messages, _ = client.list_messages("INBOX", 10)
    client.move("INBOX", [messages[0].uid], "", "trash")
    client.move("INBOX", [messages[1].uid], "", "archive")
    assert len(client.list_messages("INBOX", 10)[0]) == 3
    assert len(client.list_messages(client.folder("trash").name, 10)[0]) == 1
    assert len(client.list_messages(client.folder("archive").name, 10)[0]) == 1


def test_reconnects_after_drop(client):
    client.list_messages("INBOX", 1)
    client._conn.shutdown()
    assert len(client.list_messages("INBOX", 10)[0]) == 5
    client._conn.shutdown()
    messages, _ = client.list_messages("INBOX", 10)
    client._conn.shutdown()
    assert client.read_thread("INBOX", [messages[0].uid], "")[0]


def test_sent_copy_saved_once(client):
    message = compose.build_message(client.account, compose.Draft(to="a@b.c", subject="hi", body="é"))
    assert not client.was_sent(message["Message-ID"])
    client.save_sent(message)
    client.save_sent(message)
    assert client.was_sent(message["Message-ID"])
    assert subjects(client.list_messages(client.folder("sent").name, 10)[0]) == ["hi"]


def test_unread_count(client):
    assert client.unread_count("INBOX") == 5
    first = client.list_messages("INBOX", 10)[0][0]
    client.set_flag("INBOX", [first.uid], "", "\\Seen", True)
    assert client.unread_count("INBOX") == 4
    assert client.unread_count("Two Words") == 0
