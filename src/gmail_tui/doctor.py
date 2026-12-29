"""`gmail-tui doctor`: what works, what doesn't, and what to do about it.

People paste the result in bug reports. So it only has our own words and counts:
no addresses, no file contents, and no error texts, which can quote either.
"""

import errno
import imaplib
import json
import locale
import os
import platform
import shutil
import smtplib
import socket
import sqlite3
import ssl
import stat
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import keyring
from icalendar import Calendar
from keyring.backends import chainer, fail, null

from gmail_tui import accounts, auth, config, crash, drafts, jsonfile, store
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.client import MailClient, MailError

OK, NOTE, BAD = "ok", "note", "problem"
SIZE = (80, 24)


@dataclass(frozen=True)
class Finding:
    level: str
    text: str
    todo: str = ""


def _show(path: Path) -> str:
    """A path without the user's name."""
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


# --- this computer ---


def check_program() -> Iterator[Finding]:
    yield Finding(OK, crash.versions())
    if sys.version_info < (3, 14):
        yield Finding(BAD, "gmail-tui needs Python 3.14.", "Install it with uv, which brings its own Python.")


def check_terminal() -> Iterator[Finding]:
    if not sys.stdout.isatty():
        yield Finding(NOTE, "The output isn't going to a terminal, so the terminal wasn't checked.")
        return
    if os.environ.get("TERM", "dumb") in ("dumb", "linux"):
        yield Finding(
            BAD, "This terminal can't show everything gmail-tui draws.",
            "Use a graphical terminal such as Ghostty, Alacritty, foot or kitty.",
        )
    if os.environ.get("COLORTERM", "") not in ("truecolor", "24bit"):
        yield Finding(
            NOTE, "The terminal doesn't say that it has full color, so colors may look rough.",
            "If it does have it, set COLORTERM=truecolor.",
        )
    size = shutil.get_terminal_size()
    if size < SIZE or size.lines < SIZE[1]:
        yield Finding(
            NOTE, f"The window is {size.columns} by {size.lines} characters, which is tight.",
            f"Make it at least {SIZE[0]} by {SIZE[1]}.",
        )
    else:
        yield Finding(OK, f"The terminal is {size.columns} by {size.lines} characters.")


def check_text() -> Iterator[Finding]:
    if locale.getencoding().lower().replace("-", "") != "utf8":
        yield Finding(
            BAD, "The system language isn't set to UTF-8, so names and symbols may look wrong.",
            "Set LANG to one that ends in .UTF-8, such as en_US.UTF-8.",
        )


def check_keyring() -> Iterator[Finding]:
    todo = "To use a keyring, install one such as gnome-keyring, log in again and add your accounts again."
    in_file = "App passwords go in a private file instead, not encrypted."
    try:
        backend = keyring.get_keyring()
        usable = not isinstance(backend, (fail.Keyring, null.Keyring)) and (
            not isinstance(backend, chainer.ChainerBackend) or backend.backends
        )
        if usable:
            keyring.get_password(auth.SERVICE, "doctor")  # there's nothing by this name
    except Exception:  # each keyring has its own errors
        yield Finding(BAD, f"The system keyring doesn't answer. {in_file}", f"Unlock it, or start it. {todo}")
        return
    if usable:
        yield Finding(OK, "The system keyring works.")
    else:
        yield Finding(NOTE, f"There's no system keyring. {in_file}", todo)


# --- files ---


def check_config() -> Iterator[Finding]:
    if not config.CONFIG_PATH.exists():
        yield Finding(OK, "There's no settings file, so the default settings are used.")
        return
    try:
        json.loads(config.CONFIG_PATH.read_bytes())
    except OSError:
        yield Finding(BAD, "The settings file can't be opened.", f"Check who owns {_show(config.CONFIG_PATH)}")
        return
    except (ValueError, RecursionError) as error:
        where = f" near line {error.lineno}" if isinstance(error, json.JSONDecodeError) else ""
        yield Finding(
            BAD, f"The settings file has a mistake{where}, so the default settings are used.",
            f"Correct {_show(config.CONFIG_PATH)}, or save the settings again in gmail-tui.",
        )
        return
    _, warning = config.load_config()
    if warning:
        # Names in the file are the user's own words, so only say how many are wrong.
        yield Finding(
            NOTE, "Some settings have values that can't be used. Those are ignored.",
            "gmail-tui names them when it starts.",
        )
    else:
        yield Finding(OK, "The settings file is fine.")


def _sound(path: Path) -> bool:
    try:
        json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return False
    return True


def _private_files() -> list[Path]:
    public = {config.CONFIG_PATH.name, "welcomed"}
    top = [p for p in config.CONFIG_DIR.iterdir() if p.is_file() and p.name not in public]
    below = [
        p for name in ("insights", "messages", "cache", "calendars")
        for p in (config.CONFIG_DIR / name).rglob("*") if p.is_file()
    ]
    return top + below


def check_permissions() -> Iterator[Finding]:
    folder = config.CONFIG_DIR
    if not folder.exists():
        yield Finding(OK, "Nothing has been saved yet.")
        return
    if not os.access(folder, os.R_OK | os.W_OK | os.X_OK):
        yield Finding(BAD, f"gmail-tui can't write in {_show(folder)}", "Check who owns that folder.")
        return
    if os.stat(folder).st_uid != os.getuid():
        yield Finding(BAD, f"{_show(folder)} belongs to another user.", "Check who owns that folder.")
    try:
        # A closed folder protects what's in it.
        closed = not stat.S_IMODE(os.stat(folder).st_mode) & 0o077
        exposed = 0 if closed else sum(bool(p.stat().st_mode & 0o077) for p in _private_files())
    except OSError:
        yield Finding(BAD, "Some saved files can't be looked at.", f"Check who owns {_show(folder)}")
        return
    if exposed:
        yield Finding(
            BAD, f"Other users of this computer may be able to read {exposed} saved "
            f"file{'' if exposed == 1 else 's'}.", f"Run: chmod -R go-rwx {_show(folder)}",
        )
    else:
        yield Finding(OK, "Saved files can only be read by you.")
    free = shutil.disk_usage(folder).free // store.MB
    if free < 100:
        yield Finding(BAD, f"The disk is almost full, with {free} MB left.", "Make some room.")


def check_files() -> Iterator[Finding]:
    folder = config.CONFIG_DIR
    damaged = []
    for path in [*folder.glob("*.json"), *folder.glob("insights/*.json")]:
        what = jsonfile.CONTENTS.get(path.stem.partition("-")[0])
        if what is None or path == config.CONFIG_PATH:
            continue
        if not _sound(path):
            damaged.append(what)
    if damaged:
        yield Finding(
            BAD, f"Damaged: {', '.join(what[0].lower() + what[1:] for what in dict.fromkeys(damaged))}.",
            "gmail-tui puts damaged files aside and starts new ones. If you have a backup, restore it.",
        )
    if (path := folder / "calendar.ics").exists():
        try:
            Calendar.from_ical(path.read_bytes())
        except Exception:
            yield Finding(BAD, "The calendar file is damaged.", f"Correct {_show(path)}, or move it away.")
    messages = [p for p in folder.glob("messages/*/message.json")]
    bad = sum(drafts._read(p.parent) is None for p in messages)
    if bad:
        yield Finding(
            BAD, f"{bad} of {len(messages)} drafts and unsent messages can't be read.",
            f"They're kept in {_show(folder / 'messages')}",
        )
    aside = sum(1 for _ in folder.rglob("*.bak*"))
    if aside:
        yield Finding(
            NOTE, f"There {'is 1 damaged file that was' if aside == 1 else f'are {aside} damaged files that were'}"
            " put aside earlier.", f"Delete the .bak files in {_show(folder)} if you don't need them.",
        )
    if crash.log_path().exists():
        yield Finding(
            NOTE, "gmail-tui has crashed before.",
            f"If you report it, add {_show(crash.log_path())}, which has no mail or addresses in it.",
        )
    if not damaged and not bad:
        yield Finding(OK, "Saved files can be read.")


def _healthy(path: Path) -> bool:
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        return conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    finally:
        conn.close()


def check_saved_mail() -> Iterator[Finding]:
    with sqlite3.connect(":memory:") as conn:
        try:
            conn.execute(store.FTS_DOCS)
        except sqlite3.OperationalError:
            yield Finding(NOTE, "This Python has no text index, so searching saved mail is slower.")
    conn.close()
    paths = sorted(store.folder_path().glob("*.db"))
    if not paths:
        yield Finding(OK, "No mail is saved on this computer.")
        return
    bad = busy = 0
    for path in paths:
        try:
            bad += not _healthy(path)
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", 0) & 0xFF in store.CORRUPT:
                bad += 1
            else:
                busy += 1
    if bad:
        yield Finding(
            BAD, f"The saved mail of {bad} account{'' if bad == 1 else 's'} is damaged.",
            "Nothing is lost. gmail-tui saves it again from the server.",
        )
    if busy:
        yield Finding(NOTE, "Some saved mail couldn't be checked.", "Quit gmail-tui and try again.")
    if not bad and not busy:
        size = store.total_size() / store.MB
        yield Finding(OK, f"Saved mail is fine and takes up {size:.0f} MB.")


# --- accounts ---


def _name(number: int, account: Account) -> str:
    """Enough to tell your own accounts apart, and nobody else's business."""
    return f"Account {number} ({account.provider.name})"


def check_accounts(found: list[Account]) -> Iterator[Finding]:
    if not found:
        yield Finding(NOTE, "No account is set up.", "Start gmail-tui to add one.")
    secrets = config.CONFIG_DIR / auth.FILE
    if secrets.exists() and not _sound(secrets):
        return  # reported with the other files
    for number, account in enumerate(found, 1):
        name = _name(number, account)
        try:
            secret = auth.load_secret(account.email)
        except AuthError:
            yield Finding(BAD, f"{name}: its password can't be read.", "Unlock the system keyring.")
            continue
        if secret:
            yield Finding(OK, f"{name} is set up.")
        else:
            yield Finding(BAD, f"{name} has no saved password.", "Add the account again in gmail-tui.")


def explain(error: BaseException, oauth: bool = False) -> tuple[str, str]:
    """What went wrong with a connection, and what to do. Never the error's own text."""
    if isinstance(error, (AuthError, smtplib.SMTPAuthenticationError)):
        if oauth:
            return "the sign-in was refused", "Add the account again to sign in through the browser."
        return "the sign-in was refused", (
            "Create a new app password and add the account again. Your normal password doesn't work."
        )
    if isinstance(error, socket.gaierror):
        return "the server's name can't be looked up", "Check your internet connection and DNS."
    if isinstance(error, ssl.SSLCertVerificationError):
        return "the server's certificate isn't trusted", (
            "Check the date and time. A virus scanner or a public Wi-Fi login page can also cause this."
        )
    if isinstance(error, TimeoutError):
        return "the server didn't answer in time", "Check your connection, VPN and firewall."
    if isinstance(error, OSError) and error.errno in (errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "the server can't be reached", "Check your connection, VPN and firewall."
    if isinstance(error, (imaplib.IMAP4.error, smtplib.SMTPException, MailError)):
        return "the server gave an unexpected answer", "Try again later."
    return f"it failed ({type(error).__name__})", "Try again later."


def _sign_in_smtp(client: MailClient) -> None:
    with client._open_smtp() as smtp:
        client._login_smtp(smtp)


def check_network(found: list[Account], make_client=MailClient) -> Iterator[Finding]:
    for number, account in enumerate(found, 1):
        try:
            if not auth.load_secret(account.email):
                continue
        except AuthError:
            continue  # reported with the accounts
        client = make_client(account)
        steps = (("Reading mail", client._connect), ("Sending mail", lambda: _sign_in_smtp(client)))
        for what, step in steps:
            where = f"{what} for {_name(number, account)}"
            try:
                step()
            except Exception as error:
                problem, todo = explain(error, account.auth == "oauth")
                yield Finding(BAD, f"{where}: {problem}.", todo)
            else:
                yield Finding(OK, f"{where}: connected and signed in.")
        client.close()


# --- the report ---


def _accounts() -> list[Account]:
    """Read without putting a damaged file aside. Looking shouldn't change anything."""
    return accounts.load_accounts() if _sound(config.CONFIG_DIR / accounts.FILE) else []


def findings(network: bool = False) -> Iterator[Finding]:
    found = _accounts()
    checks = [
        check_program, check_terminal, check_text, check_keyring, check_config, check_permissions,
        check_files, check_saved_mail, lambda: check_accounts(found),
    ]
    if network:
        checks.append(lambda: check_network(found))
    for check in checks:
        try:
            yield from check()
        except Exception as error:
            yield Finding(BAD, f"A check failed ({type(error).__name__}).", "Please report this.")


def run(network: bool = False) -> int:
    problems = 0
    for finding in findings(network):
        problems += finding.level == BAD
        print(f"{finding.level:>7}  {finding.text}", flush=True)
        if finding.todo:
            print(f"{'':>7}  → {finding.todo}", flush=True)
    print()
    if problems:
        print(f"{problems} problem{'' if problems == 1 else 's'} found.")
    else:
        print("No problems found.")
    if not network and _accounts():
        print("To also try connecting to the mail servers, run: gmail-tui doctor --network")
    print("There are no addresses, passwords or mail in this report.")
    return 1 if problems else 0
