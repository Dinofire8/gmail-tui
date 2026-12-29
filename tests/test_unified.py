import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from gmail_tui import accents, signature, unified
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.client import Folder, MailClient, MailError
from gmail_tui.compose import Draft, forward, reply, with_signature
from gmail_tui.models import Email, Summary, group_threads
from gmail_tui.offline import CachedClient
from gmail_tui.search import parse
from gmail_tui.store import open_store
from gmail_tui.unified import INBOX, LOADING, SPAN, AllInboxes

START = datetime(2026, 3, 1, 12)


class Server:
    """One account. UIDs, keys and subjects are the same in every one of them."""

    def __init__(self, email, minutes=0, inbox="INBOX", count=3):
        self.account = Account(email, "gmail")
        self.inbox, self.error = inbox, None
        self.gate = threading.Event()
        self.gate.set()
        self.lists = 0
        self.mail = [
            Summary(uid, "Sam <sam@example.org>", email, f"Subject {uid}",
                    START + timedelta(hours=uid, minutes=minutes), f"<{uid}@example.org>", unread=True)
            for uid in range(1, count + 1)
        ]

    def folders(self):
        return [Folder(self.inbox, "Inbox", "inbox"), Folder("Sent", "Sent", "sent")]

    def folder(self, role):
        return next((f for f in self.folders() if f.role == role), None)

    def list_messages(self, folder, limit, offset=0, query=""):
        assert folder == self.inbox
        self.lists += 1
        self.gate.wait(10)
        if self.error:
            raise self.error
        newest = sorted(self.mail, key=lambda m: m.date, reverse=True)
        return [replace(m) for m in newest[offset:offset + limit]], len(newest) > offset + limit

    def validity(self, folder):
        return "7"

    def expect_validity(self, folder, validity):
        pass

    def check(self):
        if self.error:
            raise self.error


@pytest.fixture
def pair(monkeypatch):
    monkeypatch.setattr(unified, "PATIENCE", 0.1)
    return Server("ann@example.com"), Server("ann@example.net", minutes=30, inbox="Inbox")


def load(box, limit=10, offset=0, query=""):
    return box.list_messages(INBOX.name, limit, offset, query)


def test_same_uids_and_message_ids_stay_apart(pair):
    box = AllInboxes(list(pair))
    found, more = load(box)
    assert not more and len({m.uid for m in found}) == 6
    threads = group_threads(found)
    assert len(threads) == 6
    where = [(s.email, s.folder, s.thread.key, s.thread.uids) for s in map(box.source, threads)]
    assert where == [
        (email, folder, f"<{uid}@example.org>", [uid]) for uid in (3, 2, 1)
        for email, folder in (("ann@example.net", "Inbox"), ("ann@example.com", "INBOX"))
    ]
    for client in pair:  # what the accounts themselves have isn't touched
        assert [m.uid for m in client.mail] == [1, 2, 3]


def test_highest_uid_and_keys_with_slashes(pair):
    pair[0].mail = [Summary(SPAN - 1, "a", "b", "c", START, "<a/b/c@x>")]
    pair[1].mail = [Summary(1, "a", "b", "c", START, "uid:1")]
    box = AllInboxes(list(pair))
    sources = [box.source(t) for t in group_threads(load(box)[0])]
    assert {(s.email, s.thread.key, *s.thread.uids) for s in sources} == {
        ("ann@example.com", "<a/b/c@x>", SPAN - 1), ("ann@example.net", "uid:1", 1),
    }


def test_refuses_messages_that_dont_name_an_account(pair):
    box = AllInboxes(list(pair))
    mixed = load(box)[0][:2]
    with pytest.raises(ValueError):
        box.source(unified.Thread("x", mixed))
    with pytest.raises(ValueError):
        box.source(unified.Thread("x", [pair[0].mail[0]]))
    assert not hasattr(box, "move") and not hasattr(box, "set_flag") and not hasattr(box, "account")


def test_pages_join_without_gaps(pair):
    box = AllInboxes(list(pair))
    pair[0].mail = Server("ann@example.com", count=40).mail
    first, more = load(box, 5)
    assert more and len(first) == 5
    second, _ = load(box, 5, 5)
    everything = sorted(
        [m.date for c in pair for m in c.mail], reverse=True
    )
    assert [m.date for m in first + second] == everything[:10]
    assert box.combined([])[0] == first + second


def test_slow_account_is_added_when_it_answers(pair):
    arrived = threading.Event()
    box = AllInboxes(list(pair), arrived.set)
    pair[1].gate.clear()
    found, _ = load(box)
    assert {box.member_of(m) for m in found} == {pair[0]}
    assert box.problems == {1: LOADING} and not arrived.is_set()
    pair[1].gate.set()
    assert arrived.wait(5)
    assert len(box.combined(found)[0]) == 6 and not box.problems


def test_slow_account_isnt_asked_over_and_over(pair):
    done = threading.Semaphore(0)
    box = AllInboxes(list(pair), done.release)
    pair[1].gate.clear()
    for _ in range(4):
        load(box)
    pair[1].gate.set()
    assert done.acquire(timeout=5) and done.acquire(timeout=5)  # the answer, and a fresher one
    time.sleep(0.05)
    assert pair[1].lists == 2 and not box.jobs


def test_answer_to_an_old_question_is_dropped(pair):
    arrived = threading.Event()
    box = AllInboxes(list(pair), arrived.set)
    pair[1].gate.clear()
    load(box, query="old")
    pair[1].gate.set()
    found, _ = load(box, query="new")
    assert len(found) == 6 and box.asked == (10, "new")
    assert not box.problems and not box.jobs


@pytest.mark.parametrize("error, words", [
    (AuthError("no"), "can't sign in"), (OSError("down"), "offline"), (MailError("odd"), "can't load"),
])
def test_failing_account_keeps_what_was_shown(pair, error, words):
    box = AllInboxes(list(pair))
    before, _ = load(box)
    pair[1].error = error
    assert len(load(box)[0]) == 3
    assert box.combined(before)[0] == before
    assert box.problems == {1: words}


def test_fails_only_if_every_account_does(pair):
    box = AllInboxes(list(pair))
    pair[0].error = MailError("first")
    load(box)
    box.check()
    pair[1].error = MailError("second")
    with pytest.raises(MailError):
        load(box)
    with pytest.raises(MailError):
        box.check()


def test_saved_mail_from_each_account(pair):
    clients = [CachedClient(c, open_store(c.account.email)) for c in pair]
    assert AllInboxes(clients).saved_list("", 10) is None
    assert all(c.lists == 0 for c in pair)
    load(AllInboxes(clients))
    box = AllInboxes(clients)
    found, more = box.saved_list("", 4)
    assert len(found) == 4 and more
    assert box.source(group_threads(found)[0]).folder == "Inbox"
    pair[1].error = OSError("down")
    assert len(load(box)[0]) == 6  # saved mail stands in
    assert box.problems == {1: "offline"} and not box.offline
    pair[0].error = OSError("down")
    load(box)
    assert box.offline and box.saved_at


def test_search_everywhere(pair):
    clients = [CachedClient(c, open_store(c.account.email)) for c in pair]
    box = AllInboxes(clients)
    load(box)
    hits, saved, _ = box.search_saved(parse("subject:2"))
    assert len(hits) == 2 and saved == 6 and len({h.key for h in hits}) == 2
    owners = [box.own_hit(h) for h in hits]
    assert [(c.account.email, h.folder, h.summary.uid) for c, h in owners] == [
        ("ann@example.net", "Inbox", 2), ("ann@example.com", "INBOX", 2),
    ]
    for client, hit in owners:
        assert client.saved_conversation(hit).uids == [2]
    pair[0].error = MailError("no")
    hits, _ = box.search_server(parse("sam"))
    assert {box.own_hit(h)[0] for h in hits} == {clients[1]}
    assert box.unsearched == ["ann@example.com"]


# --- letters and colors ---


def test_badges_differ_and_dont_depend_on_order():
    emails = ["ann@example.com", "ann@example.net", "ann2@example.com", "bo@example.com", "@", "é@x"]
    found = accents.badges(emails, {})
    assert accents.badges(emails[::-1], {}) == found
    assert len({b.letter for b in found.values()}) == len({b.color for b in found.values()}) == 6
    assert found["bo@example.com"].letter == "B"
    many = accents.badges([f"a{n}@a.a" for n in range(50)], {})
    assert len(many) == 50


def test_chosen_color_is_kept_for_that_account():
    emails = ["ann@example.com", "bo@example.com"]
    color = accents.badges(emails, {})["bo@example.com"].color
    found = accents.badges(emails, {"ann@example.com": color})
    assert found["ann@example.com"].color == color != found["bo@example.com"].color
    accents.save({"ann@example.com": color, "bo@example.com": "nonsense"})
    assert accents.load() == {"ann@example.com": color}
    accents.forget("ann@example.com")
    assert accents.load() == {}


# --- signatures ---

EMAIL = Email(1, "Hi", "Sam <sam@example.org>", "ann@example.com", date="Mon", body="one\n\n-- \nAnn\n")


def swapped(body, old, new):
    change = signature.swap(body, old, new)
    return body if change is None else body[:change[0]] + change[2] + body[change[1]:]


@pytest.mark.parametrize("draft", [Draft(), reply(EMAIL, "ann@example.com"), forward(EMAIL)])
@pytest.mark.parametrize("typed", ["", "Hello\n\nmy -- text", "Hello\n"])
@pytest.mark.parametrize("old, new", [("Ann", "Bo\nWork"), ("Ann", ""), ("", "Bo"), ("Ann", "Ann")])
def test_swapping_signatures(draft, typed, old, new):
    body = typed + with_signature(draft, old).body
    after = swapped(body, old, new)
    assert after == typed + with_signature(draft, new).body
    assert swapped(after, new, old) == body


def test_edited_signature_is_left_alone():
    body = with_signature(reply(EMAIL, "ann@example.com"), "Ann").body.replace("Ann", "Annie", 1)
    assert signature.swap(body, "Ann", "Bo") is None
    # The same signature inside a forwarded message isn't yours to change.
    assert signature.swap("\n\nFYI" + forward(EMAIL).body, "Ann", "Bo") is None


# --- counting unread mail ---


class Connection:
    def select(self, folder):
        return "OK", [b"9"]

    def response(self, name):
        return name, [b"7"]

    def noop(self):
        return "OK", [b""]

    def uid(self, *args):
        assert args == ("SEARCH", "UNSEEN")
        return "OK", [b"4 8 15"]


def test_unread_count_uses_saved_mail_when_offline(pair):
    client = MailClient(pair[0].account)
    client._conn = Connection()
    assert client.unread_count("INBOX") == 3
    cached = CachedClient(pair[0], open_store(pair[0].account.email))
    pair[0].unread_count = lambda folder: pair[0].check() or 9
    assert cached.unread_count("INBOX") == 9
    pair[0].error = OSError("down")
    with pytest.raises(OSError):
        cached.unread_count("INBOX")
    pair[0].error = None
    cached.list_messages("INBOX", 10)
    pair[0].error = OSError("down")
    assert cached.unread_count("INBOX") == 3
