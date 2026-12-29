import errno
import imaplib
import os
import socket
import ssl

import keyring
import pytest
from keyring.backends import fail

from gmail_tui import accounts, auth, config, crash, doctor, drafts, jsonfile, main, store
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.compose import Draft

ME = Account("private.person@example.com", "gmail", name="Private Person")
PRIVATE = ("private", "person", "example.com", "hunter2", "secret plans")


def report(network=False):
    return list(doctor.findings(network))


def texts(level, network=False):
    return " ".join(f"{f.text} {f.todo}" for f in report(network) if f.level == level)


def test_new_installation_has_no_problems(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["doctor"])
    assert stopped.value.code == 0
    said = capsys.readouterr().out
    assert "No account is set up" in said and "No problems found" in said
    assert not config.CONFIG_DIR.exists()  # looking changes nothing


def test_everything_damaged_changes_nothing_and_says_nothing_private(capsys, monkeypatch):
    accounts.save_active(ME)
    auth.save_secret(ME.email, "hunter2")
    with drafts.create() as held:
        held.save(drafts.Saved(ME.email, Draft(subject="secret plans")))
        path = held.folder / "message.json"
        path.write_text(path.read_text()[:-9])
    config.CONFIG_PATH.write_text('{"private person": \n hunter2')
    for name in ("later", "templates", "secrets", "accents"):
        (config.CONFIG_DIR / f"{name}.json").write_text("{secret plans")
    (config.CONFIG_DIR / "calendar.ics").write_text("BEGIN:VCALENDAR\nsecret plans")
    mail = store.store_path(ME.email)
    mail.parent.mkdir()
    mail.write_bytes(b"hunter2" * 1000)
    crash.write(ValueError("hunter2"))
    os.chmod(config.CONFIG_DIR, 0o755)
    os.chmod(config.CONFIG_DIR / "accounts.json", 0o644)
    before = {p: p.read_bytes() for p in config.CONFIG_DIR.rglob("*") if p.is_file()}
    assert doctor.run() == 1
    said = capsys.readouterr().out
    assert {p: p.read_bytes() for p in config.CONFIG_DIR.rglob("*") if p.is_file()} == before
    for word in ("mistake near line 2", "snippets", "snoozes", "app passwords", "calendar file", "1 of 1 drafts",
                 "chmod", "saved mail of 1 account", "crashed before"):
        assert word in said
    assert not [word for word in PRIVATE if word in said.lower()]
    assert "A check failed" not in said


def test_healthy_files():
    accounts.save_active(ME)
    auth.save_secret(ME.email, "hunter2")
    config.save_config({"downloads": "/x"})
    mail = store.Store(store.store_path(ME.email))
    mail.save_folders([("INBOX", "Inbox", "inbox")])
    assert texts(doctor.BAD) == ""
    assert "Saved mail is fine" in texts(doctor.OK) and "Account 1 (Gmail) is set up" in texts(doctor.OK)
    mail.close()
    assert "Saved mail is fine" in texts(doctor.OK)


def test_keyrings(monkeypatch):
    keyring.set_keyring(fail.Keyring())
    assert "no system keyring" in texts(doctor.NOTE)

    def locked(*args):
        raise RuntimeError("private person")

    monkeypatch.setattr(keyring, "get_password", locked)
    monkeypatch.setattr(keyring, "get_keyring", object)
    assert "doesn't answer" in texts(doctor.BAD)


def test_missing_password():
    accounts.save_active(ME)
    assert "no saved password" in texts(doctor.BAD, network=True)


class Client:
    """Stands in for the connection to a mail server."""

    def __init__(self, imap=None, smtp=None):
        self.imap, self.smtp = imap, smtp

    def _connect(self):
        if self.imap:
            raise self.imap

    def _open_smtp(self):
        if self.smtp:
            raise self.smtp
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def _login_smtp(self, smtp):
        assert smtp is self

    def close(self):
        pass


@pytest.mark.parametrize(("error", "words"), [
    (AuthError("private.person@example.com"), "refused"),
    (socket.gaierror(-2, "example.com"), "looked up"),
    (ssl.SSLCertVerificationError("example.com"), "certificate"),
    (TimeoutError("example.com"), "in time"),
    (OSError(errno.ENETUNREACH, "example.com"), "can't be reached"),
    (imaplib.IMAP4.error("private person"), "unexpected answer"),
    (ZeroDivisionError("private person"), "ZeroDivisionError"),
])
def test_network(error, words):
    auth.save_secret(ME.email, "hunter2")
    for client in (Client(imap=error), Client(smtp=error)):
        found = list(doctor.check_network([ME], lambda account: client))
        assert sorted(f.level for f in found) == [doctor.OK, doctor.BAD]
        said = " ".join(f"{f.text} {f.todo}" for f in found)
        assert words in said and not [word for word in PRIVATE if word in said.lower()]


def test_network_is_an_option(monkeypatch):
    accounts.save_active(ME)
    auth.save_secret(ME.email, "hunter2")
    monkeypatch.setattr(doctor.MailClient, "_connect", lambda self: pytest.fail("connected"))
    report()


def test_a_failing_check_does_not_stop_the_others(monkeypatch):
    def broken(*args):
        raise ValueError("private person")

    monkeypatch.setattr(jsonfile, "CONTENTS", None)
    monkeypatch.setattr(doctor, "check_program", broken)
    said = texts(doctor.BAD)
    assert "A check failed (ValueError)" in said and "private" not in said
    assert "No account" in texts(doctor.NOTE)
