import os
import sqlite3
import threading
from datetime import date, datetime, timedelta

import pytest

from gmail_tui import config, search, store as storage
from gmail_tui.accounts import Account
from gmail_tui.client import Folder, MailError
from gmail_tui.models import Attachment, Email, Summary
from gmail_tui.offline import CachedClient
from gmail_tui.search import Term, parse, parse_date
from gmail_tui.store import MARK, Store, delete_all, delete_store, dumps, loads, open_store, store_path

ME = "me@example.com"
TODAY = date(2026, 3, 18)  # a Wednesday


def row(uid, sender="Sam <sam@example.com>", subject="", key="", **more):
    return Summary(
        uid, sender, ME, subject or f"Subject {uid}", datetime(2026, 1, 1) + timedelta(days=uid),
        key or f"<{uid}@example.com>", **more,
    )


def mail(uid, body="", **more):
    return Email(uid, f"Subject {uid}", "sam@example.com", ME, body=body or f"text {uid}", **more)


class Server:
    """Stands in for MailClient, with an off switch."""

    def __init__(self):
        self.account = Account(ME, "gmail")
        self.down = False
        self.uidvalidity = "1"
        self.expected = {}
        self.calls = []
        self.during = None
        self.rows = {"INBOX": [row(i, unread=True) for i in (1, 2, 3)], "All": []}
        self.sizes = {}

    def _reach(self, name):
        self.calls.append(name)
        if self.down:
            raise MailError("Can't reach Gmail") from OSError("no network")
        if self.during:
            self.during()

    def check(self):
        self._reach("check")

    def folders(self):
        if "folders" not in self.calls:  # MailClient remembers them too
            self._reach("folders")
        return [Folder("INBOX", "Inbox", "inbox"), Folder("All", "All Mail", "all")]

    def list_messages(self, folder, limit, offset=0, query=""):
        self._reach("list")
        rows = sorted((loads(dumps(m)) for m in self.rows[folder]), key=lambda m: -m.uid)
        return rows[offset:offset + limit], len(rows) > offset + limit

    def read_thread(self, folder, uids, key):
        self._reach("read")
        return [mail(uid) for uid in sorted(uids, reverse=True)], 0

    def thread_size(self, folder, uids, key):
        self._reach("size")
        return max(self.sizes.get(uid, 100) for uid in uids)

    def set_flag(self, folder, uids, key, flag, on):
        self._reach("flag")
        for m in self.rows[folder]:
            if m.uid in uids:
                m.unread = not on

    def move(self, folder, uids, key, role):
        self._reach("move")
        self.rows[folder] = [m for m in self.rows[folder] if m.uid not in uids]

    def validity(self, folder):
        return self.uidvalidity

    def expect_validity(self, folder, validity):
        self.expected[folder] = validity


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def client(server):
    return CachedClient(server, open_store(ME))


def uids(result):
    return [m.uid for m in result[0]]


# --- saved lists and messages ---


def test_offline_shows_saved_mail_and_recovers(client, server):
    client.list_messages("INBOX", 2)
    client.read_thread("INBOX", [3], "<3@example.com>")
    server.down = True
    assert uids(client.list_messages("INBOX", 2)) == [3, 2] and client.offline
    assert client.saved_at.date() == date.today()
    assert client.read_thread("INBOX", [3], "<3@example.com>")[0][0].body == "text 3"
    with pytest.raises(MailError, match="wasn't saved"):
        client.read_thread("INBOX", [2], "<2@example.com>")
    with pytest.raises(MailError, match="nothing was changed"):
        client.set_flag("INBOX", [3], "", "\\Seen", True)
    with pytest.raises(MailError, match="nothing was changed"):
        client.move("INBOX", [3], "", "trash")
    assert client.saved_list("INBOX", 5)[0][0].unread
    assert uids(client.saved_list("INBOX", 5)) == [3, 2]
    server.down = False
    client._failed_at = -10
    assert uids(client.list_messages("INBOX", 5)) == [3, 2, 1] and not client.offline


def test_opens_from_disk_after_a_restart(client, server):
    client.folders()
    client.list_messages("INBOX", 5)
    client.store.close()
    storage._stores.clear()
    server.calls.clear()
    again = CachedClient(server, open_store(ME))
    assert again.folder("all").label == "All Mail"
    assert uids(again.saved_list("INBOX", 2)) == [3, 2]
    assert server.calls == [] and server.expected == {"INBOX": "1"}


def test_unknown_folder_offline_is_an_error(client, server):
    server.down = True
    with pytest.raises(MailError, match="reach"):
        client.list_messages("INBOX", 5)


def test_read_only_asks_the_server_once(client, server):
    client.list_messages("INBOX", 5)
    for _ in range(2):
        assert client.read_thread("INBOX", [2], "k")[0][0].uid == 2
    assert server.calls.count("read") == 1
    # A new reply in the conversation means it has to be read again.
    assert len(client.read_thread("INBOX", [2, 3], "k")[0]) == 2
    assert server.calls.count("read") == 2


def test_partly_saved_conversation_only_when_the_newest_is_there(client, server):
    client.list_messages("INBOX", 5)
    client.read_thread("INBOX", [2], "k")
    server.down = True
    assert client.read_thread("INBOX", [1, 2], "k")[1] == 1
    with pytest.raises(MailError):
        client.read_thread("INBOX", [2, 3], "k")


def test_messages_gone_from_the_server_are_dropped(client, server):
    server.rows["INBOX"] = [row(i) for i in range(1, 11)]
    client.list_messages("INBOX", 4)
    client.list_messages("INBOX", 4, 4)
    assert uids(client.saved_list("INBOX", 20)) == [10, 9, 8, 7, 6, 5, 4, 3]
    server.rows["INBOX"] = [m for m in server.rows["INBOX"] if m.uid not in (10, 8, 5)]
    client.list_messages("INBOX", 4)
    assert uids(client.saved_list("INBOX", 20)) == [9, 7, 6, 4, 3]
    server.rows["INBOX"] = []
    client.list_messages("INBOX", 4)
    assert uids(client.saved_list("INBOX", 20)) == []


def test_changes_reach_saved_mail(client, server):
    client.list_messages("INBOX", 5)
    client.read_thread("INBOX", [3], "k")
    client.set_flag("INBOX", [2], "", "\\Seen", True)
    client.move("INBOX", [3], "k", "archive")
    saved = client.saved_list("INBOX", 5)[0]
    assert [(m.uid, m.unread) for m in saved] == [(2, False), (1, True)]
    assert client.store.read_thread("INBOX", [3], "k") is None
    assert not client.search_saved(parse("subject:3"))[0]


def test_cleaning_up_a_sender_reaches_saved_mail(client, server):
    client.list_messages("INBOX", 10)
    client.read_thread("INBOX", [2], "<2@example.com>")
    server.move_batch = lambda folder, uids, validity, role: server.move(folder, uids, "", role)
    client.move_batch("INBOX", [1, 2], b"1", "trash")
    server.down = True
    assert uids(client.list_messages("INBOX", 10)) == [3]
    with pytest.raises(MailError):
        client.read_thread("INBOX", [2], "<2@example.com>")
    with pytest.raises(MailError, match="nothing was changed"):
        client.move_batch("INBOX", [3], b"1", "trash")
    assert uids(client.list_messages("INBOX", 10)) == [3]


def test_changes_still_on_their_way_show_everywhere(client, server):
    client.list_messages("INBOX", 5)
    seen = []

    def during():
        server.during = None
        seen.append(uids(client.saved_list("INBOX", 5)))
        seen.append([h.summary.uid for h in client.search_saved(parse("subject"))[0]])

    server.during = during
    client.move("INBOX", [3], "", "trash")
    assert seen == [[2, 1], [2, 1]]


def test_slow_list_cannot_undo_a_change(client, server):
    """The list is fetched first, but finishes while a move is waiting."""
    client.list_messages("INBOX", 5)
    thread = threading.Thread(target=client.move, args=("INBOX", [3], "", "trash"))

    def during():
        server.during = None
        thread.start()
        while not client._changes:
            pass

    server.during = during
    assert uids(client.list_messages("INBOX", 5)) == [2, 1]
    thread.join(5)
    assert uids(client.saved_list("INBOX", 5)) == [2, 1]


def test_gmail_copies_under_other_labels_change_too(client, server):
    server.rows = {"INBOX": [row(1, key="77", unread=True)], "All": [row(9, key="77", unread=True)]}
    server.rows["All"][0].date = server.rows["INBOX"][0].date
    server.rows["All"][0].subject = "Subject 1"
    client.list_messages("INBOX", 5)
    client.list_messages("All", 5)
    [hit] = client.search_saved(parse("subject"))[0]
    client.set_flag("INBOX", [1], "77", "\\Seen", True)
    assert not client.saved_list("All", 5)[0][0].unread
    client.move("INBOX", [1], "77", "archive")
    assert uids(client.saved_list("All", 5)) == [9]


def test_new_uidvalidity_forgets_the_folder(client, server):
    client.list_messages("INBOX", 5)
    client.read_thread("INBOX", [3], "k")
    server.uidvalidity = "2"
    server.rows["INBOX"] = [row(3, subject="Another message")]
    client.list_messages("INBOX", 5)
    assert [m.subject for m in client.saved_list("INBOX", 5)[0]] == ["Another message"]
    assert client.store.read_thread("INBOX", [3], "k") is None


def test_fetch_ahead_takes_small_unread_mail(client, server):
    server.rows["INBOX"][0].unread = False
    server.sizes[3] = 10_000_000
    client.list_messages("INBOX", 5)
    assert client.has_ahead
    client.fetch_next()
    assert "read" not in server.calls  # too large
    client.fetch_next()
    assert client.store.has_thread("INBOX", [2], "<2@example.com>")
    client.fetch_next()
    assert not client.has_ahead and server.calls.count("read") == 1


def test_fetch_ahead_gives_way(client, server):
    client.list_messages("INBOX", 5)
    client._waiting = 1
    client.fetch_next()
    assert "size" not in server.calls and client.has_ahead


def test_closed_store_just_passes_through(server):
    client = CachedClient(server, storage.no_store())
    assert uids(client.list_messages("INBOX", 5)) == [3, 2, 1]
    client.read_thread("INBOX", [3], "k")
    client.set_flag("INBOX", [3], "", "\\Seen", True)
    assert client.saved_list("INBOX", 5) is None and not client.has_ahead
    assert client.search_saved(parse("subject")) == ([], 0, 0)
    assert not storage.folder_path().exists()


# --- the file ---


def test_files_are_private_and_deleted(client):
    client.list_messages("INBOX", 5)
    files = list(storage.folder_path().iterdir())
    assert len(files) == 3
    assert {os.stat(f).st_mode & 0o777 for f in files} == {0o600}
    assert os.stat(storage.folder_path()).st_mode & 0o777 == 0o700
    assert ME not in str(files) and storage.total_size() > 0
    delete_store(ME)
    assert not list(storage.folder_path().iterdir())
    client.list_messages("INBOX", 5)  # a late save doesn't bring the file back
    assert not list(storage.folder_path().iterdir())
    open_store(ME).save_list("INBOX", "1", [row(1)], True, False)
    delete_all()
    assert not list(storage.folder_path().iterdir())


def test_corrupt_file_is_rebuilt():
    path = store_path(ME)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database" * 1000)
    store = Store(path)
    store.save_list("INBOX", "1", [row(i) for i in range(500)], True, False)
    assert len(store.read_list("INBOX", 900)[0]) == 500
    store.close()
    data = bytearray(path.read_bytes())
    data[4096:] = b"\xff" * (len(data) - 4096)
    path.write_bytes(data)
    store = Store(path)
    store.read_list("INBOX", 5)
    store.save_list("INBOX", "1", [row(1)], True, False)
    assert uids(store.read_list("INBOX", 5)) == [1]


def test_other_version_is_rebuilt():
    store = open_store(ME)
    store.save_list("INBOX", "1", [row(1)], True, False)
    store.close()
    conn = sqlite3.connect(store.path)
    conn.execute("PRAGMA user_version = 5")
    conn.close()
    store = Store(store.path)
    assert store.read_list("INBOX", 5) is None
    store.save_list("INBOX", "1", [row(2)], True, False)
    assert uids(store.read_list("INBOX", 5)) == [2]


def test_size_cap_drops_the_oldest_texts():
    store = open_store(ME, max_mb=1)
    store.save_list("INBOX", "1", [row(i) for i in range(40)], True, False)
    for uid in range(40):
        body = os.urandom(40_000).hex()
        store.save_thread("INBOX", "1", f"t{uid}", [mail(uid, body)], 0)
    assert not store.has_thread("INBOX", [0], "t0") and store.has_thread("INBOX", [39], "t39")
    assert len(store.read_list("INBOX", 50)[0]) == 40
    assert store.path.stat().st_size < 2.5 * storage.MB


def test_large_attachments_are_named_but_not_saved(monkeypatch, client, server):
    monkeypatch.setattr(storage, "LARGE_MESSAGE", 100)
    big = mail(3, attachments=[Attachment("big.zip", "application/zip", b"x" * 200)])
    server.read_thread = lambda *_: (server._reach("read"), ([big], 0))[1]
    client.list_messages("INBOX", 5)
    for _ in range(2):  # online it is always read whole
        assert client.read_thread("INBOX", [3], "k")[0][0].attachments
    server.down = True
    saved = client.read_thread("INBOX", [3], "k")[0][0]
    assert "big.zip" in saved.body and "text 3" in saved.body and not saved.attachments
    assert client.search_saved(parse("has:attachment"))[0]


def test_saved_mail_keeps_the_original(client, server):
    raw = (
        b"From: Bank <a@example.com>\r\nSubject: Hi\r\nAuthentication-Results: mx; spf=fail\r\n"
        b"Content-Type: text/html\r\n\r\n<h1>Title</h1><p><b>bold</b></p>"
        b"<img src='https://t.example.com/p.gif' width=1 height=1>"
    )
    original = Email.from_bytes(raw, 1)
    assert original.marks and original.pixels and original.auth_results
    server.read_thread = lambda folder, uids, key: ([original], 0)
    client.list_messages("INBOX", 10)
    client.read_thread("INBOX", [1], "<1@example.com>")
    server.down = True
    [saved], _ = client.read_thread("INBOX", [1], "<1@example.com>")
    assert saved == original and saved.raw == raw


def test_many_threads():
    store = open_store(ME)
    errors = []

    def work(number):
        try:
            for i in range(10):
                store.save_list(f"f{number}", "1", [row(i)], True, False)
                store.save_thread(f"f{number}", "1", "k", [mail(i)], 0)
                store.search(parse("text"))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and store.counts() == (6, 6)


def test_saved_fields_survive_unknown_ones():
    email = mail(1, links=[("a", "https://example.com")], attachments=[Attachment("a", "b", b"\0c")])
    assert loads(dumps(email)) == email
    assert loads(dumps(row(1))) == row(1)
    text = dumps(row(1)).replace('"uid":1', '"uid":1,"gone_field":5')
    assert loads(text) == row(1)
    with pytest.raises(ValueError):
        loads('{"$": "object", "type": "os:system", "value": {}}')


# --- searching ---


@pytest.fixture(params=[True, False], ids=["fts", "plain"])
def store(request, monkeypatch):
    if not request.param:
        monkeypatch.setattr(storage, "FTS_DOCS", "CREATE VIRTUAL TABLE docs USING missing(a)")
    store = open_store(ME)
    store.save_folders([("INBOX", "Inbox", "inbox"), ("Junk", "Spam", "spam"), ("W", "Work stuff", "")])
    store.save_list("INBOX", "1", [
        row(1, "Ana Pérez <ana@example.com>", "Lunch on friday", unread=True),
        row(2, "Bob <bob@example.com>", "Invoice 50% off_er", starred=True),
        row(3, "Li <li@example.com>", "会议 安排明天"),
    ], True, False)
    store.save_list("Junk", "1", [row(4, subject="Lunch prize")], True, False)
    store.save_list("W", "1", [row(5, subject="Quarterly plan")], True, False)
    store.save_thread("INBOX", "1", "<2@example.com>", [
        mail(2, "x " * 300 + "the lunch receipt is attached", attachments=[Attachment("r", "a/b", b"1")])
    ], 0)
    assert store.fts == request.param
    return store


@pytest.mark.parametrize("text, expected", [
    ("lunch", [2, 1]), ("lun fri", [1]), ("from:ana", [1]), ("from:bob lunch", [2]),
    ("subject:lunch", [1]), ("to:me@example.com is:unread", [1]), ("has:attachment", [2]),
    ("is:starred", [2]), ("lunch in:spam", [4]), ("in:work", [5]), ("安排", [3]), ("50%", [2]),
    ('"receipt is"', [2]), ("nothinglikethis", []), ("before:2026-01-03", [1]),
    ("after:2026-01-03 before:2026-01-05", [3, 2]),
])
def test_search(store, text, expected):
    assert [h.summary.uid for h in store.search(parse(text))] == expected


@pytest.mark.parametrize("text", [
    '"', '"" OR', "a AND", "NOT", "NEAR(a b)", "a*", "^a", "(", "subject:", 'from:"', "{a} : b", "-x",
    "'; DROP TABLE messages; --", "%", "_", "\\", "a\0b", "\ud800", "🙂", 'x" OR sender:"y', "+", "body:x",
])
def test_any_text_is_safe(store, text):
    if not parse(text).empty:
        store.search(parse(text))
        query = parse(text)
        for term in query.terms:  # the guard would hide an error, so run it bare as well
            if store.fts and not storage._needs_scan(term):
                store._conn.execute(
                    "SELECT 1 FROM docs WHERE docs MATCH ?", (storage.match_expression([term]),)
                ).fetchall()
    assert store.counts()[0] == 5


def test_matches_are_marked(store):
    [second, first] = store.search(parse("lunch"))
    assert first.subject.startswith(MARK + "Lunch")
    assert MARK + "lunch" in second.snippet and len(second.snippet) < 300


def test_accents_do_not_matter_with_fts():
    store = open_store(ME)
    store.save_list("INBOX", "1", [row(1, "Ana Pérez <a@example.com>")], True, False)
    [hit] = store.search(parse("perez"))
    assert MARK + "Pérez" in hit.sender


@pytest.mark.parametrize("text, first, after", [
    ("today", (2026, 3, 18), (2026, 3, 19)), ("yesterday", (2026, 3, 17), (2026, 3, 18)),
    ("wed", (2026, 3, 18), (2026, 3, 19)), ("last wednesday", (2026, 3, 11), (2026, 3, 12)),
    ("friday", (2026, 3, 13), (2026, 3, 14)), ("last week", (2026, 3, 9), (2026, 3, 16)),
    ("this month", (2026, 3, 1), (2026, 4, 1)), ("last month", (2026, 2, 1), (2026, 3, 1)),
    ("last year", (2025, 1, 1), (2026, 1, 1)), ("3 days ago", (2026, 3, 15), (2026, 3, 16)),
    ("2w", (2026, 3, 4), (2026, 3, 5)), ("a month ago", (2026, 2, 18), (2026, 2, 19)),
    ("jan 5", (2026, 1, 5), (2026, 1, 6)), ("5th january 2024", (2024, 1, 5), (2024, 1, 6)),
    ("december", (2025, 12, 1), (2026, 1, 1)), ("2026", (2026, 1, 1), (2027, 1, 1)),
    ("2025-12", (2025, 12, 1), (2026, 1, 1)), ("2024/02/29", (2024, 2, 29), (2024, 3, 1)),
])
def test_dates(text, first, after):
    assert parse_date(text, TODAY) == (date(*first), date(*after))


@pytest.mark.parametrize("text", ["", "5", "soon", "2026-13", "feb 30", "99999999 weeks ago", "jan feb", "²d"])
def test_not_dates(text):
    assert parse_date(text, TODAY) is None


def test_parse():
    query = parse('from:"Sam Smith" after:last week rent is:unread before:today', TODAY)
    assert query.terms == [Term("Sam Smith", "sender", True), Term("rent")]
    assert (query.after, query.before, query.unread) == (date(2026, 3, 9), TODAY, True)
    assert parse("on:yesterday", TODAY).before == TODAY
    assert parse("https://example.com/a").terms == [Term("https://example.com/a")]
    assert parse("before:someday").problems and parse("before:").empty and parse("is:un").empty
    assert not parse("is:un").problems and parse("is:blue").problems


def test_server_queries():
    query = parse('from:"Sam Smith" rent has:attachment is:unread after:2026-01-05', TODAY)
    assert search.to_gmail(query) == 'from:"Sam Smith" rent has:attachment is:unread after:2026/01/05'
    assert search.to_imap(query) == [
        ("FROM", "Sam Smith"), ("TEXT", "rent"), ("UNSEEN", ""), ("SINCE", "5-Jan-2026"),
    ]


def test_server_search_saves_what_it_finds(client, server):
    server.rows["All"] = [row(50, subject="Old thing")]
    [hit], ignored = client.search_server(parse("thing"))
    assert hit.from_server and hit.label == "All Mail" and not ignored
    assert [h.summary.uid for h in client.search_saved(parse("thing"))[0]] == [50]
    assert client.saved_list("All", 5) is None  # only part of the folder is known


def test_recent_and_saved_searches():
    for n in range(12):
        search.remember(ME, f"q{n}")
    search.remember(ME, "q5")
    assert search.toggle_saved(ME, "q7")
    saved, recent = search.load_searches(ME)
    assert saved == ["q7"] and recent[:2] == ["q5", "q11"] and "q7" not in recent
    path = config.CONFIG_DIR / "searches.json"
    assert path.stat().st_mode & 0o777 == 0o600
    search.forget(ME, recent_only=True)
    assert search.load_searches(ME) == (["q7"], [])
    assert not search.toggle_saved(ME, "q7")
    search.forget(ME)
    assert search.load_searches(ME) == ([], [])
    path.write_text("[1")
    assert search.load_searches(ME) == ([], [])
