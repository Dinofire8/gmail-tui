import json
import os
import stat
import subprocess
import sys
import time
import zipfile

import keyring
import pytest

from gmail_tui import accents, accounts, auth, autopilot, backup, config, drafts, instance, jsonfile, later, people
from gmail_tui import templates
from gmail_tui.accounts import Account
from gmail_tui.autopilot import Rule
from gmail_tui.calendar import feeds
from gmail_tui.calendar.book import Book
from gmail_tui.calendar.events import Event, now
from gmail_tui.compose import Draft
from gmail_tui.models import Attachment

ME = Account("me@example.com", "gmail", name="Me", signature="Me")


def fill():
    accounts.save_active(ME)
    auth.save_secret(ME.email, "hunter2")
    jsonfile.write_json(auth.FILE, {"other@example.com": "hunter2"})
    (config.CONFIG_DIR / "credentials.json").write_text('{"client_secret": "hunter2"}')
    config.save_config({"downloads": "/mine", "keys": {"mail.archive": "b"}, "my_password": "hunter2"})
    accents.save({ME.email: "#ffffff"})
    templates.save_templates([templates.Template("Hello", "Hi {name}")])
    later.Later(print).put(later.Item(ME.email, "snooze", "k", "Sam", "Lunch", 1, 2, 3))
    people.save_note(ME.email, "sam@example.com", "Sam", "likes tea")
    with autopilot.changing(ME.email, create=True) as book:
        book.rules.append(Rule(senders=["a@example.com"], move="trash", on=True))
    start = now()
    Book().add(Event("Dentist", start, start))
    jsonfile.write_json("calendars.json", [{"id": "abc", "name": "Work"}])
    (config.CONFIG_DIR / "cache").mkdir()
    (config.CONFIG_DIR / "cache" / "x.db").write_text("mail")
    for state, subject in (("draft", "Half"), ("queued", "Waiting"), ("sending", "Going")):
        with drafts.create() as held:
            held.save(drafts.Saved(
                ME.email, Draft(to="sam@example.com", subject=subject, attachments=[Attachment("a", "x/y", b"data")]),
                state, send_at=time.time() - 5, message_id="<1@example.com>",
            ))


@pytest.fixture
def made(tmp_path):
    fill()
    target = tmp_path / "mine.zip"
    assert backup.backup(str(target)) == 0
    return target


def move_to_new_computer(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "new")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "new" / "config.json")


def test_no_secrets_and_private(made):
    assert made.stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(made) as archive:
        names = archive.namelist()
        assert not any(b"hunter2" in archive.read(name) for name in names)
    assert not {"secrets.json", "credentials.json", "calendars.json", "cache/x.db"} & set(names)
    assert not [p for p in made.parent.iterdir() if p.name.endswith(".tmp")]


def test_round_trip(made, tmp_path, monkeypatch, capsys):
    move_to_new_computer(tmp_path, monkeypatch)
    assert backup.restore(str(made)) == 0  # nothing here yet, so no question
    assert accounts.load_accounts() == [ME]
    cfg, warning = config.load_config()
    assert cfg["downloads"] == "/mine" and cfg["keys"] == {"mail.archive": "b"} and not warning
    assert accents.load() and templates.load_templates()[0].name == "Hello"
    assert later.Later(print).items[0].subject == "Lunch"
    assert people.load_notes(ME.email)["sam@example.com"]["nickname"] == "Sam"
    [rule] = autopilot.load(ME.email).rules
    assert rule.senders == ["a@example.com"] and not rule.on
    assert b"Dentist" in (config.CONFIG_DIR / "calendar.ics").read_bytes()
    found = {s.draft.subject: s for s in drafts.saved_messages()}
    assert set(found) == {"Half", "Waiting", "Going"}
    for saved in found.values():  # a backup never sends mail
        assert saved.state == drafts.DRAFT
    assert "may already" in found["Waiting"].note and not found["Half"].note
    with drafts.hold(found["Half"].id) as held:
        assert held.load().draft.attachments == [Attachment("a", "x/y", b"data")]
    for path in config.CONFIG_DIR.rglob("*"):
        assert path.is_dir() or not path.stat().st_mode & 0o077, path
    assert "practice" in capsys.readouterr().out


def test_restore_asks_and_keeps_a_copy(made, monkeypatch, capsys):
    config.save_config({"downloads": "/later"})
    accounts.save_active(Account("new@example.com", "yahoo"))
    with drafts.create() as held:
        held.save(drafts.Saved(ME.email, Draft(subject="Newer")))
    assert backup.restore(str(made)) == 1  # nobody to ask
    assert "--yes" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda question: "n")
    assert backup.restore(str(made)) == 1
    assert config.load_config()[0]["downloads"] == "/later"
    assert not list(config.CONFIG_DIR.glob("before-restore*"))
    monkeypatch.setattr("builtins.input", lambda question: "y")
    assert backup.restore(str(made)) == 0
    said = capsys.readouterr().out
    assert "Your settings" in said and "The list of accounts" in said and "Your snippets" not in said
    assert config.load_config()[0]["downloads"] == "/mine"
    assert {a.email for a in accounts.load_accounts()} == {ME.email, "new@example.com"}
    assert len(drafts.saved_messages()) == 4
    [safety] = config.CONFIG_DIR.glob("before-restore*")
    assert safety.stat().st_mode & 0o777 == 0o600
    assert backup.restore(str(safety), yes=True) == 0
    assert config.load_config()[0]["downloads"] == "/later"


def test_damaged_files_are_left_out_and_not_lost(made, capsys):
    (config.CONFIG_DIR / "later.json").write_text("{nope")
    again = made.with_name("again.zip")
    assert backup.backup(str(again)) == 0
    assert "snoozes and reminders" in capsys.readouterr().err
    assert backup.restore(str(made), yes=True) == 0
    assert (config.CONFIG_DIR / "later.json.bak").read_text() == "{nope"
    assert later.Later(print).items


def test_backup_never_replaces_without_asking(made, tmp_path, capsys):
    before = made.read_bytes()
    assert backup.backup(str(made)) == 1 and made.read_bytes() == before
    assert backup.backup(str(made), yes=True) == 0
    folder = tmp_path / "folder"
    folder.mkdir()
    assert backup.backup(str(folder)) == 0 and len(list(folder.iterdir())) == 1
    assert backup.backup(str(tmp_path / "missing" / "x.zip")) == 1


def test_nothing_to_back_up(tmp_path):
    assert backup.backup(str(tmp_path / "x.zip")) == 1
    assert list(tmp_path.glob("*.zip")) == [] and not config.CONFIG_DIR.exists()


# --- hostile archives ---


def remake(source, target, change=None, extra=()):
    """A copy of a backup with some files changed or added."""
    with zipfile.ZipFile(source) as old, zipfile.ZipFile(target, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            new.writestr(name, change(name, data) if change else data)
        for name, data in extra:
            new.writestr(name, data)
    return target


def link(name):
    info = zipfile.ZipInfo(name)
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


@pytest.mark.parametrize("extra", [
    ("../evil", b"x"), ("/tmp/evil", b"x"), ("insights/../../evil", b"x"), ("secrets.json", b"{}"),
    ("credentials.json", b"{}"), ("messages/../secrets.json", b"{}"), ("messages\\..\\x", b"x"),
    (f"messages/{'a' * 32}/lock", b""), (f"messages/{'a' * 32}/{'b' * 64}", b"wrong hash"),
    ("insights/autopilot-0123456789abcdef.json", b'{"rules": [{"senders": 5}]}'),
    ("insights/people-0123456789abcdef.json", b"[" * 100_000),
    (link("sprints.json"), b"/etc/passwd"),
])
def test_hostile_files_are_refused(made, tmp_path, monkeypatch, capsys, extra):
    bad = remake(made, tmp_path / "bad.zip", extra=[extra])
    move_to_new_computer(tmp_path, monkeypatch)
    before = {p for p in tmp_path.iterdir()}
    assert backup.restore(str(bad), yes=True) == 1
    assert "damaged or wasn't made" in capsys.readouterr().err
    assert not config.CONFIG_DIR.exists() and {p for p in tmp_path.iterdir()} == before


def test_message_cannot_point_outside_its_folder(made, tmp_path, capsys):
    def change(name, data):
        if not name.endswith("message.json"):
            return data
        content = json.loads(data)
        content["attachments"] = [{"filename": "a", "content_type": "x/y", "file": "../../secrets.json"}]
        return json.dumps(content).encode()

    assert backup.restore(str(remake(made, tmp_path / "bad.zip", change)), yes=True) == 1


def test_accounts_and_settings_are_filtered(made, tmp_path, monkeypatch):
    def change(name, data):
        if name == "accounts.json":
            return json.dumps([{"email": "a@example.com", "provider_id": "evil"}, {
                "email": "b@example.com", "provider_id": "gmail"}]).encode()
        return b'{"downloads": "/x", "evil": 1, "inbox": {"evil": 1}}' if name == "config.json" else data

    bad = remake(made, tmp_path / "bad.zip", change)
    move_to_new_computer(tmp_path, monkeypatch)
    assert backup.restore(str(bad)) == 0
    assert [a.email for a in accounts.load_accounts()] == ["b@example.com"]
    assert "evil" not in config.CONFIG_PATH.read_text()


@pytest.mark.parametrize("limit", ["MAX_FILE", "MAX_TOTAL", "MAX_TEXTS", "MAX_ATTACHMENT", "MAX_COUNT"])
def test_limits(made, monkeypatch, limit):
    monkeypatch.setattr(backup, limit, 3)
    assert backup.restore(str(made), yes=True) == 1


def test_size_that_lies(made, tmp_path, monkeypatch, capsys):
    """A small file that claims to be small, and unpacks to a lot."""
    bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(made) as old, zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as new:
        new.writestr(backup.ABOUT, old.read(backup.ABOUT))
        new.writestr("sprints.json", b" " * (30 * backup.MB))
    data = bomb.read_bytes().replace((30 * backup.MB).to_bytes(4, "little"), (10).to_bytes(4, "little"))
    bomb.write_bytes(data)
    assert backup.restore(str(bomb), yes=True) == 1


def test_not_a_backup(tmp_path, capsys):
    other = tmp_path / "x.zip"
    other.write_bytes(b"PK nonsense")
    assert backup.restore(str(other)) == 1 and backup.restore(str(tmp_path)) == 1
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("readme.txt", "hi")
    assert backup.restore(str(other)) == 1
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr(backup.ABOUT, '{"format": 99}')
    assert backup.restore(str(other)) == 1 and "newer version" in capsys.readouterr().err


def test_restore_needs_the_app_closed(made, tmp_path, capsys):
    script = (
        "import sys, time\nfrom pathlib import Path\nfrom gmail_tui import config, instance\n"
        "config.CONFIG_DIR = Path(sys.argv[1])\n"
        "with instance.running() as free:\n    print(free, flush=True)\n    sys.stdin.read()\n"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", script, str(config.CONFIG_DIR)], text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "HOME": str(tmp_path)},
    )
    assert other.stdout.readline() == "True\n"
    with instance.running() as free:
        assert free  # several copies are fine
    assert backup.restore(str(made), yes=True) == 1 and "Quit it first" in capsys.readouterr().err
    other.communicate("")
    with instance.alone() as free, instance.running() as app:
        assert free and not app
    assert backup.restore(str(made), yes=True) == 0
    assert keyring.get_password(auth.SERVICE, ME.email) == "hunter2"
