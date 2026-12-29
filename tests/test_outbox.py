import json
import os
import smtplib
import stat
import subprocess
import sys
import time
from datetime import datetime

import pytest

from gmail_tui import config, drafts, outbox, templates, writing
from gmail_tui.accounts import Account
from gmail_tui.client import MailClient, MailError, MaybeSent
from gmail_tui.compose import FORWARDED, Draft, build_message
from gmail_tui.drafts import Saved
from gmail_tui.models import Attachment, Email
from gmail_tui.schedule import parse_when, span

ME = Account("me@example.com", "gmail", name="Mel Example")


class Client:
    account = ME

    def __init__(self, result=None):
        self.result, self.sent = result, []

    def send(self, message):
        self.sent.append(message)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def store(state=outbox.QUEUED, send_at=0.0, **fields):
    draft = Draft("sam@example.com", subject="Hi", body="hello", **fields)
    with drafts.create() as held:
        held.save(Saved(ME.email, draft, state, send_at, "<id@example.com>", saved_at=time.time()))
        return held.id


def state(ident):
    return next((s.state for s in drafts.saved_messages() if s.id == ident), None)


# --- storage ---


def test_saved_message_round_trip_and_permissions():
    files = [Attachment("a.bin", "x/y", b"\0\1"), Attachment("b.txt", "text/plain", b"b")]
    ident = store(attachments=files, in_reply_to="<1@x>", references="<0@x> <1@x>", markdown=True)
    folder = config.CONFIG_DIR / "messages" / ident
    for path in folder.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    with drafts.hold(ident) as held:
        saved = held.load()
        assert saved.draft.attachments == files and saved.draft.references == "<0@x> <1@x>"
        assert saved.draft.markdown
        saved.draft.attachments = files[1:]
        held.save(saved)
        assert len(list(folder.iterdir())) == 3  # message, lock and the file that's left
        assert held.load().draft.attachments == files[1:]
    assert drafts.discard(ident, (drafts.DRAFT,)) is False
    assert drafts.discard(ident, (outbox.QUEUED,)) and not folder.exists()


def test_failed_write_keeps_the_previous_version(monkeypatch):
    ident = store(drafts.DRAFT)

    def full(*_):
        raise OSError("disk full")

    with drafts.hold(ident) as held:
        saved = held.load()
        saved.draft.body = "new"
        monkeypatch.setattr(os, "replace", full)
        with pytest.raises(OSError):
            held.save(saved)
        monkeypatch.undo()
        assert held.load().draft.body == "hello"
        assert not list(held.folder.glob(".*"))


def test_only_one_holder_and_no_save_after_release():
    ident = store(drafts.DRAFT)
    held = drafts.hold(ident)
    assert drafts.hold(ident) is None and not drafts.discard(ident, (drafts.DRAFT,))
    saved = held.load()
    held.release()
    with pytest.raises(OSError):
        held.save(saved)
    drafts.hold(ident).release()


# --- sending ---


def test_sent_once_then_gone():
    ident, client = store(), Client()
    saved, message = outbox.deliver(ident, lambda _: client)
    assert saved.state == outbox.SENT and message["Message-ID"] == "<id@example.com>"
    assert outbox.deliver(ident, lambda _: client) is None
    assert len(client.sent) == 1 and drafts.saved_messages() == []


def test_marked_on_disk_before_the_server_hears_of_it():
    seen = []

    class Watching(Client):
        def send(self, message):
            seen.append(state(ident))
            assert outbox.deliver(ident, lambda _: self) is None  # a second app
            assert outbox.recover() == []  # nor does it think we died

    ident = store()
    outbox.deliver(ident, lambda _: Watching())
    assert seen == [outbox.SENDING]


def test_not_sent_if_the_mark_cannot_be_written(monkeypatch):
    ident, client = store(), Client()
    monkeypatch.setattr(drafts, "write_private", lambda *_: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        outbox.deliver(ident, lambda _: client)
    assert client.sent == [] and state(ident) == outbox.QUEUED


def test_sent_but_not_recorded_is_never_retried(monkeypatch):
    ident = store()

    class Filling(Client):
        def send(self, message):
            super().send(message)
            monkeypatch.setattr(drafts, "write_private", lambda *_: (_ for _ in ()).throw(OSError()))
            monkeypatch.setattr(drafts.Hold, "delete", lambda _: None)

    client = Filling()
    outbox.deliver(ident, lambda _: client)
    monkeypatch.undo()
    assert state(ident) == outbox.SENDING
    assert outbox.deliver(ident, lambda _: client) is None and len(client.sent) == 1


@pytest.mark.parametrize("result, expected", [
    (MailError("refused"), outbox.FAILED),
    (MaybeSent("broke"), outbox.UNSURE),
    (RuntimeError("bug"), outbox.UNSURE),
    ("Sent, but Gmail refused: a@example.com", outbox.PARTIAL),
])
def test_outcomes_stay_visible_and_are_not_retried(result, expected):
    ident, client = store(), Client(result)
    saved, _ = outbox.deliver(ident, lambda _: client)
    assert saved.state == expected and saved.note
    assert [s.state for s in outbox.outbox()] == [expected]
    assert outbox.deliver(ident, lambda _: client) is None and len(client.sent) == 1


def test_waits_for_its_time_and_its_account():
    later = store(send_at=time.time() + 60)
    assert outbox.deliver(later, lambda _: Client()) is None

    def missing(email):
        raise MailError(f"{email} is gone")

    saved, _ = outbox.deliver(store(), missing)
    assert saved.state == outbox.FAILED and "me@example.com is gone" in saved.note


def test_missing_attachment_file_is_not_sent():
    ident, client = store(attachments=[Attachment("a", "x/y", b"1")]), Client()
    for path in (config.CONFIG_DIR / "messages" / ident).iterdir():
        if len(path.name) == 64:
            path.unlink()
    saved, _ = outbox.deliver(ident, lambda _: client)
    assert saved.state == outbox.FAILED and client.sent == []


def test_killed_while_sending_is_unsure(tmp_path):
    """A real process, killed for real, between the mark and the server's answer."""
    ident = store()
    script = (
        "import sys, os, signal\n"
        "from pathlib import Path\n"
        "from gmail_tui import config, outbox\n"
        "from gmail_tui.accounts import Account\n"
        "config.CONFIG_DIR = Path(sys.argv[1])\n"
        "class Client:\n"
        "    account = Account('me@example.com', 'gmail')\n"
        "    def send(self, message): os.kill(os.getpid(), signal.SIGKILL)\n"
        "outbox.deliver(sys.argv[2], lambda _: Client())\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(config.CONFIG_DIR), ident],
        env={**os.environ, "HOME": str(tmp_path)}, timeout=30,
    )
    assert done.returncode < 0 and state(ident) == outbox.SENDING
    [saved] = outbox.recover()
    assert saved.state == outbox.UNSURE
    client = Client()
    assert outbox.deliver(ident, lambda _: client) is None and client.sent == []
    held, saved = outbox.reopen(ident, (outbox.UNSURE,))
    held.release()
    assert "already" in saved.note and state(ident) == drafts.DRAFT


def test_overdue_gets_a_moment_to_be_stopped():
    due = time.time() - 3600
    ident, soon = store(send_at=due), store(send_at=time.time() - 5)
    [(saved, was)] = outbox.postpone_late(10)
    assert saved.id == ident and was == due and saved.send_at > time.time() + 5
    assert [s.id for s, _ in outbox.postpone_late(10, late=0)] == [soon]


# --- the SMTP boundary ---


class Smtp:
    def __init__(self, error=None, goodbye=None):
        self.error, self.goodbye = error, goodbye

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.goodbye:
            raise self.goodbye

    def login(self, *_):
        if self.error and self.error[0] == "login":
            raise self.error[1]

    def send_message(self, _):
        if self.error and self.error[0] == "send":
            raise self.error[1]
        return {}


@pytest.mark.parametrize("error, kind", [
    (("login", smtplib.SMTPServerDisconnected("gone")), MailError),
    (("login", TimeoutError("slow")), MailError),
    (("send", smtplib.SMTPServerDisconnected("gone")), MaybeSent),
    (("send", TimeoutError("slow")), MaybeSent),
    (("send", smtplib.SMTPDataError(552, b"too big")), MailError),
    (("send", smtplib.SMTPSenderRefused(550, b"no", "me@example.com")), MailError),
])
def test_client_tells_not_sent_from_maybe_sent(error, kind):
    client = MailClient(ME, "secret")
    client._open_smtp = lambda: Smtp(error)
    with pytest.raises(MailError) as caught:
        client.send(build_message(ME, Draft("sam@example.com")))
    assert type(caught.value) is kind


def test_trouble_saying_goodbye_still_counts_as_sent():
    client = MailClient(ME, "secret")
    client._open_smtp = lambda: Smtp(goodbye=smtplib.SMTPResponseException(500, b"?"))
    assert client.send(build_message(ME, Draft("sam@example.com"))) is None


# --- times ---

NOW = datetime(2026, 12, 28, 14, 30)  # a Monday


@pytest.mark.parametrize("text, expected", [
    ("in 2 hours", "2026-12-28 16:30"),
    ("1h30m", "2026-12-28 16:00"),
    ("in half an hour", "2026-12-28 15:00"),
    ("in a week", "2027-01-04 14:30"),
    ("in 3 days", "2026-12-31 14:30"),
    ("tomorrow 8am", "2026-12-29 08:00"),
    ("Tomorrow at 8:15 PM", "2026-12-29 20:15"),
    ("8am tomorrow", "2026-12-29 08:00"),
    ("noon tomorrow", "2026-12-29 12:00"),
    ("tomorrow", "2026-12-29 08:00"),
    ("tomorrow morning", "2026-12-29 08:00"),
    ("mon 9:00", "2027-01-04 09:00"),
    ("mon 15:00", "2026-12-28 15:00"),
    ("next monday 15:00", "2027-01-04 15:00"),
    ("friday afternoon", "2027-01-01 13:00"),
    ("next week", "2027-01-04 08:00"),
    ("tonight", "2026-12-28 20:00"),
    ("this evening", "2026-12-28 18:00"),
    ("tonight midnight", "2026-12-29 00:00"),
    ("9am", "2026-12-29 09:00"),
    ("17:45", "2026-12-28 17:45"),
    ("dec 31", "2026-12-31 08:00"),
    ("31 december 9:30", "2026-12-31 09:30"),
    ("jan 2 9am", "2027-01-02 09:00"),
    ("jan 2 2028 9am", "2028-01-02 09:00"),
    ("2027-02-03 10:00", "2027-02-03 10:00"),
    ("12am", "2026-12-29 00:00"),
    ("12pm tomorrow", "2026-12-29 12:00"),
])
def test_parse_when(text, expected):
    assert f"{parse_when(text, NOW):%Y-%m-%d %H:%M}" == expected


@pytest.mark.parametrize("text", [
    "", "at", "soon", "9", "today 9am", "2026-01-01", "feb 30", "tomorrow 25:00", "13pm", "mon 31",
    "in 99999999 weeks",
])
def test_parse_when_refuses(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW)


def test_span():
    assert [span(s) for s in (1, 59, 3600, 5400, 50000, 200000)] == [
        "1 second", "59 seconds", "1 hour", "1 hour 30 min", "14 hours", "2 days",
    ]


# --- checks, templates and Markdown ---


def test_problems():
    quote = "\n\nOn Mon, Sam wrote:\n> see attached {file}\n"
    fine = Draft("a@example.com", subject="Re: attachment", body="Thanks!" + quote)
    assert writing.problems(fine) == []
    undated = Draft("a@example.com", subject="Re: x", body="\n\nsam@example.com wrote:\n> hi")
    assert "written anything" in writing.problems(undated)[0]
    signed = Draft("a@example.com", subject="x", body="Hi\n\n-- \nAttachments are confidential")
    assert writing.problems(signed) == []
    many = ", ".join(f"p{i}@example.com" for i in range(6))
    found = " ".join(writing.problems(
        Draft("a@example.com", many, "", "I attached the {thing}", in_reply_to="<1@x>")
    ))
    for part in ("“attached”", "subject is empty", "{thing}", "7 people", "and 4 more"):
        assert part in found
    assert "written anything" in writing.problems(Draft("a@example.com", subject="x"))[0]
    assert writing.problems(Draft("a@example.com", subject="x", body=f"\n{FORWARDED}\nhi")) == []


def test_count_ignores_quotes():
    assert writing.count("one two\n\n> three") == "2 words · under a minute to read"
    assert writing.count("word " * 660) == "660 words · 3 min read"


def test_template_fill_and_storage():
    text = "{name} {fullname} {date} {me} {project}"
    filled = templates.fill(text, ME, '"Lee, Sam" <sam@example.com>', NOW)
    assert filled == "Sam Lee, Sam December 28, 2026 Mel Example {project}"
    assert templates.fill("{name}", ME, "sam@example.com") == "{name}"
    assert templates.load_templates() == templates.STARTERS
    templates.save_templates([])
    assert templates.load_templates() == []
    path = config.CONFIG_DIR / "templates.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_text(json.dumps({"no": 1}))
    with pytest.raises(ValueError):
        templates.load_templates()


def test_markdown_message():
    body = "**Hi** <script>x</script> [a](javascript:alert) \n\nBye\n-- \nMel"
    message = build_message(ME, Draft("a@example.com", body=body, markdown=True,
                                      attachments=[Attachment("a", "x/y", b"1")]))
    kinds = [part.get_content_type() for part in message.walk()]
    assert kinds == [
        "multipart/mixed", "multipart/alternative", "text/plain", "text/html", "x/y",
    ]
    html = message.get_body(("html",)).get_content()
    assert "<strong>Hi</strong>" in html and "&lt;script&gt;" in html
    assert "<script" not in html and "href" not in html and "<h2" not in html
    again = Email.from_bytes(message.as_bytes())
    assert again.body.startswith("Hi <script>") and len(again.attachments) == 1
    assert message.get_body(("plain",)).get_content().startswith("**Hi** <script>")
    plain = build_message(ME, Draft("a@example.com", body=body))
    assert plain.get_content_type() == "text/plain"
