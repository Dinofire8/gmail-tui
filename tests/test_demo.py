import socket
import subprocess
import sys
import time
import webbrowser
from dataclasses import replace
from datetime import datetime

import keyring.core
import pytest

from gmail_tui import accounts, autopilot, config, drafts
from gmail_tui.autopilot import Rule
from gmail_tui.autopilot_run import InboxMail, run_rules, undo
from gmail_tui.compose import Draft, build_message
from gmail_tui.demo import letters
from gmail_tui.demo.app import MAIN, DemoApp, DemoBadge
from gmail_tui.demo.client import DemoClient, Mailbox
from gmail_tui.demo.sandbox import ShortMemory, sandbox
from gmail_tui.tui.screens.inbox import MailScreen


async def settle(pilot, turns=8):
    for _ in range(turns):
        await pilot.pause(0.04)


def mailbox():
    now = datetime.now()
    return Mailbox(MAIN.email, letters.current(now) + letters.history(now), letters.arrivals())


def test_sandbox_replaces_everything_real_and_puts_it_back():
    before = config.CONFIG_DIR, keyring.core._keyring_backend, webbrowser.open
    with sandbox() as opened:
        folder = config.CONFIG_DIR
        assert folder != before[0] and "demo" in str(folder)
        assert isinstance(keyring.get_keyring(), ShortMemory)
        webbrowser.open("https://example.com/")
        assert opened == ["https://example.com/"]
        with pytest.raises(OSError, match="never uses the network"):
            socket.create_connection(("127.0.0.1", 9), timeout=1)
        with socket.socket() as plain, pytest.raises(OSError, match="never uses the network"):
            plain.connect(("127.0.0.1", 9))
        accounts.save_active(MAIN)
        assert folder.exists()
    assert (config.CONFIG_DIR, keyring.core._keyring_backend, webbrowser.open) == before
    assert not folder.exists() and not before[0].exists()
    with socket.socket() as plain, pytest.raises(ConnectionRefusedError):
        plain.connect(("127.0.0.1", 9))


def test_demo_is_imported_after_the_sandbox():
    """Otherwise modules could remember the real folders."""
    code = "import sys, gmail_tui.demo.sandbox; sys.exit(any(m.startswith('gmail_tui.tui') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], timeout=30).returncode == 0


def test_mail_is_invented_varied_and_never_in_the_future():
    box = mailbox()
    found, more = DemoClient(MAIN, box).list_messages("All Mail", 5000)
    assert not more and len(found) > 500
    assert max(m.date for m in found) <= datetime.now()
    assert (max(m.date for m in found) - min(m.date for m in found)).days > 330
    for item in box.items.values():
        for word in item.raw.decode("utf-8", "replace").replace("<", " ").replace(">", " ").split():
            if "@" in word and "." in word.rpartition("@")[2]:
                assert word.rpartition("@")[2].strip('",;)').split("?")[0].endswith(
                    ("example.com", "example.org", "example.net")
                ), word


def test_client_reads_searches_and_changes():
    client = DemoClient(MAIN, mailbox())
    assert client.folder("inbox").name == "INBOX" and client.folder("archive") is None
    goose = [m for m in client.list_messages("INBOX", 200)[0] if "goose" in m.subject]
    assert len(goose) == 3 and len({m.thread_key for m in goose}) == 1
    emails, _ = client.read_thread("INBOX", [goose[0].uid], goose[0].thread_key)
    assert len(emails) == 3 and emails[0].attachments[0].data.startswith(b"\x89PNG")
    assert client.list_messages("All Mail", 50, 0, "from:june has:attachment")[0][0].uid == goose[0].uid
    assert client.list_messages("All Mail", 50, 0, [("FROM", "june"), ("UNSEEN", "")])[0]
    invites = client.list_messages("INBOX", 50, 0, "subject:invitation")[0]
    assert client.read_thread("INBOX", [invites[0].uid], invites[0].thread_key)[0][0].calendars

    client.set_flag("INBOX", [goose[0].uid], goose[0].thread_key, "\\Seen", True)
    client.move("INBOX", [goose[0].uid], goose[0].thread_key, "archive")
    assert not client.find_thread("INBOX", goose[0].thread_key)
    archived = client.find_thread("All Mail", goose[0].thread_key)
    assert len(archived) == 4 and not any(m.unread for m in archived)

    uids, _, validity = client.find_from("All Mail", "deals@shop.example.com")
    client.move_batch("All Mail", uids, validity, "trash")
    assert not client.find_from("All Mail", "deals@shop.example.com")[0]


def test_sending_lands_in_sent_and_gets_an_answer(monkeypatch):
    box = mailbox()
    client = DemoClient(MAIN, box)
    message = build_message(MAIN, Draft(to="June <june@example.org>", subject="Goose plan", body="Run."))
    assert client.send(message) is None
    assert client.list_messages("Sent", 1)[0][0].subject == "Goose plan"
    assert client.was_sent(message["Message-ID"])
    start = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: start + 30)
    newest = client.list_messages("INBOX", 1)[0][0]
    assert newest.subject == "Re: Goose plan" and newest.unread and "june@" in newest.sender
    assert newest.thread_key == client.list_messages("Sent", 1)[0][0].thread_key


def test_anything_else_fails_instead_of_connecting():
    with pytest.raises(Exception, match="part of the demo"):
        DemoClient(MAIN, mailbox())._run(lambda conn: conn.uid("EXPUNGE", "1"))


def test_mail_rules_work_in_the_demo():
    box = mailbox()
    box.coming = []
    mail = InboxMail(DemoClient(MAIN, box))
    now = datetime.now()
    with autopilot.changing(MAIN.email, create=True) as book:
        book.rules.append(Rule(
            senders=["quack@example.com"], mark_read=True, move="archive", on=True,
            since=int(now.timestamp()) - 5,
        ))
    assert not run_rules(mail).done
    item = box.add(replace(letters.current(now)[0], sender="Duck <quack@example.com>", when=now,
                           talk="", home="INBOX", unread=True, starred=False))
    [run] = run_rules(mail).done
    assert item.home == "" and item.seen and len(run.items) == 1
    assert undo(mail, run.id) == (1, [])
    assert item.home == "INBOX" and not item.seen
    assert not run_rules(mail).done


async def test_demo_app():
    with sandbox() as opened:
        app = DemoApp(opened)
        async with app.run_test(size=(120, 40)) as pilot:
            await settle(pilot)
            assert app.screen.query_one(DemoBadge).region.right == 120
            assert len(drafts.drafts()) == 1
            await pilot.press("1")
            await settle(pilot, 15)
            assert isinstance(app.screen, MailScreen) and app.screen.query(DemoBadge)
            assert any("goose" in t.latest.subject for t in app.screen.threads)
            await pilot.press("enter")
            await settle(pilot)
            assert "481 920" in str(app.screen.query_one("#message").content)
            webbrowser.open("https://example.com/pond")
            await pilot.pause(0.6)
            assert any("example.com/pond" in n.message for n in app._notifications)
            assert len(accounts.load_accounts()) == 2
