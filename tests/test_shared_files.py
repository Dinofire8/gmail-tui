"""Files that are damaged, or changed by two copies of the app at once."""

import json
import os
import subprocess
import sys
import threading
from dataclasses import asdict

import pytest

from gmail_tui import (
    accents, accounts, auth, autopilot, config, drafts, jsonfile, later, localdata, people, search, store,
)
from gmail_tui.accounts import Account
from gmail_tui.calendar import feeds
from gmail_tui.compose import Draft
from gmail_tui.models import Attachment
from gmail_tui.tui.app import GmailApp

ME = "me@example.com"
BAD = ["{nope", "", "\xff\xfe", "[" * 200_000, "null", '"text"', "7"]


@pytest.mark.parametrize("text", BAD)
@pytest.mark.parametrize(("name", "load"), [
    ("accounts.json", accounts.load_accounts),
    ("later.json", lambda: later.Later(print).items),
    ("accents.json", accents.load),
    ("searches.json", lambda: search.load_searches(ME)[0]),
    ("calendars.json", feeds.load_feeds),
    ("secrets.json", auth._read_file),
])
def test_damaged_files_are_kept_and_reported(name, load, text):
    config.CONFIG_DIR.mkdir()
    path = config.CONFIG_DIR / name
    path.write_text(text, encoding="latin-1")
    assert not load() and not load()
    assert path.with_name(f"{name}.bak").read_text(encoding="latin-1") == text
    assert not path.exists() and len(jsonfile.notices) == 1


def test_earlier_damaged_copies_are_not_replaced():
    config.CONFIG_DIR.mkdir()
    for text in ("{one", "{two", "{three"):
        (config.CONFIG_DIR / "later.json").write_text(text)
        jsonfile.read_json("later.json", list)
    kept = {p.name: p.read_text() for p in config.CONFIG_DIR.glob("*.bak*")}
    assert kept == {"later.json.bak": "{one", "later.json.bak2": "{two", "later.json.bak3": "{three"}


def test_rules_that_make_no_sense_are_kept():
    localdata.save("autopilot", ME, {"rules": 5})
    assert autopilot.load(ME) == autopilot.Book()
    kept = localdata.path_for("autopilot", ME)
    assert kept.with_name(f"{kept.name}.bak").exists() and "rules" in jsonfile.notices[0]


def test_one_bad_account_does_not_hide_the_others():
    good = Account(ME, "gmail")
    jsonfile.write_json("accounts.json", [asdict(good), {"email": 5, "provider_id": "gmail"}, "x", {}])
    assert accounts.load_accounts() == [good]


def test_private_permissions():
    accounts.save_active(Account(ME, "gmail"))
    config.save_config({"downloads": "/tmp"})
    for path in config.CONFIG_DIR.iterdir():
        assert path.stat().st_mode & 0o077 == 0, path


def test_only_changed_settings_are_saved():
    before, _ = config.load_config()
    mine, _ = config.load_config()
    mine["inbox"]["max_results"] = 10
    config.save_config({"downloads": "/elsewhere", "inbox": {"lanes": True}})  # another copy of the app
    config.save_config(config.changed(mine, before))
    now, _ = config.load_config()
    assert now["downloads"] == "/elsewhere" and now["inbox"]["lanes"] and now["inbox"]["max_results"] == 10
    mine["theme"]["primary"] = "#ffffff"
    assert config.changed(mine, before)["color_scheme"] == mine["color_scheme"]


def test_two_copies_do_not_lose_changes(tmp_path):
    """Real processes, each adding to the same files."""
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from gmail_tui import config, later, people, search\n"
        "config.CONFIG_DIR = Path(sys.argv[1])\n"
        "config.CONFIG_PATH = config.CONFIG_DIR / 'config.json'\n"
        "who = sys.argv[2]\n"
        "mine = later.Later(print)\n"
        "for n in range(15):\n"
        "    mine.put(later.Item('me@example.com', 'snooze', f'{who}{n}', 'x', 'y', 0, 0))\n"
        "    people.save_note('me@example.com', f'{who}{n}@example.com', 'nick', '')\n"
        "    search.toggle_saved('me@example.com', f'{who}{n}')\n"
        "    config.save_config({'keys': {}, 'inbox': {f'{who}{n}': 1}})\n"
    )
    copies = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(config.CONFIG_DIR), who],
            env={**os.environ, "HOME": str(tmp_path)},
        ) for who in "abc"
    ]
    assert [c.wait(timeout=60) for c in copies] == [0, 0, 0]
    assert len(later.Later(print).items) == 45
    assert len(people.load_notes(ME)) == 45 and len(search.load_searches(ME)[0]) == 45
    assert len(json.loads(config.CONFIG_PATH.read_text())["inbox"]) == 45
    assert not list(config.CONFIG_DIR.rglob("*.tmp"))


def test_lock_waits_and_gives_up(monkeypatch):
    monkeypatch.setattr(jsonfile, "PATIENCE", 0.05)
    with jsonfile.locked(), jsonfile.locked():
        failed = []

        def other():
            try:
                accents.save({})
                accents.forget(ME)
            except OSError as error:
                failed.append(str(error))

        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert "Try again" in failed[0]


def test_damaged_mail_store_is_kept_once_and_deleted_with_the_rest():
    path = store.store_path(ME)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not a database" * 1000)
    kept = path.with_name(f"{path.name}.bak")
    mail = store.Store(path)
    mail.save_folders([("INBOX", "Inbox", "inbox")])
    assert mail.folders() and kept.read_bytes().startswith(b"not a") and len(jsonfile.notices) == 1
    mail._conn.execute("DROP TABLE bodies")
    mail.close()
    mail = store.Store(path)
    assert mail.folders() == [] and kept.read_bytes().startswith(b"SQLite")
    mail.close()
    path.unlink()
    store.delete_all()
    assert not list(path.parent.iterdir())


async def test_the_app_starts_with_everything_damaged():
    config.CONFIG_DIR.mkdir()
    names = ("config", "accounts", "later", "accents", "searches", "sprints", "calendars", "secrets", "templates")
    for name in names:
        (config.CONFIG_DIR / f"{name}.json").write_text("{nope")
    (config.CONFIG_DIR / "calendar.ics").write_text("BEGIN:VCALENDAR\nBEGIN:VEVENT\nEND:VCAL")
    folder = config.CONFIG_DIR / "messages" / ("a" * 32)
    folder.mkdir(parents=True)
    (folder / "message.json").write_text("{nope")
    app = GmailApp()
    async with app.run_test() as pilot:
        await pilot.pause(1.2)
        told = " ".join(n.message for n in app._notifications)
        assert "default settings" in told and "list of accounts" in told and "draft" in told
        assert app.is_running
    assert (config.CONFIG_DIR / "config.json").read_text() == "{nope"


def test_a_damaged_draft_is_kept(monkeypatch):
    with drafts.create() as held:
        held.save(drafts.Saved(ME, Draft(subject="fine")))
    with drafts.create() as held:
        held.save(drafts.Saved(ME, Draft(subject="hurt", attachments=[Attachment("a", "x/y", b"1")])))
        bad = held.folder
    text = (bad / "message.json").read_text()
    (bad / "message.json").write_text(text[:-20])
    os.utime(bad, (0, 0))
    for _ in range(3):
        assert [s.draft.subject for s in drafts.saved_messages()] == ["fine"]
        os.utime(bad, (0, 0))  # old enough for leftovers to be cleaned up
    assert (bad / "message.json.bak").read_text() == text[:-20] and len(jsonfile.notices) == 1


@pytest.mark.parametrize("change", [
    {"send_at": "soon"}, {"cursor": 5}, {"draft": []}, {"account": None},
    {"attachments": [{"filename": "a", "content_type": "x/y", "file": "../../secrets.json"}]},
    {"attachments": [{"filename": "a", "content_type": "x/y", "file": "/etc/passwd"}]},
])
def test_messages_are_checked_before_use(change):
    with drafts.create() as held:
        held.save(drafts.Saved(ME, Draft(subject="x")))
        path = held.folder / "message.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | change))
        assert held.load() is None
