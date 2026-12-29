"""Saving what you made in gmail-tui to one file, and bringing it back.

A backup is a zip file with copies of a few known files. Whatever a backup
contains, restoring it can't write anywhere else, send mail or switch on a rule.
"""

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import uuid
import zipfile
import zlib
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path

from icalendar import Calendar

from gmail_tui import autopilot, config, drafts, instance, jsonfile
from gmail_tui.accounts import PROVIDERS, Account
from gmail_tui.autopilot import Book, Rule
from gmail_tui.templates import Template

FORMAT = 1
ABOUT = "gmail-tui-backup.json"
CALENDAR = "calendar.ics"
MB = 1024 * 1024
MAX_FILE = 20 * MB
MAX_ATTACHMENT = 30 * MB
MAX_TOTAL = 1024 * MB
MAX_TEXTS = 100 * MB  # kept in memory while restoring
MAX_COUNT = 20_000

PLAIN = {
    "config.json": dict, "accounts.json": list, "templates.json": list, "later.json": list,
    "accents.json": dict, "searches.json": dict, "sprints.json": dict,
}
FOR_ACCOUNT = re.compile(r"insights/(autopilot|people|unsubscribed)-[0-9a-f]{16}\.json")
MESSAGE = re.compile(r"messages/([0-9a-f]{32})/message\.json")
ATTACHMENT = re.compile(r"messages/([0-9a-f]{32})/([0-9a-f]{64})")
BROKEN = (
    zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError, ValueError,
)


class BackupError(Exception):
    """The message is shown as is."""


def _known(name: str) -> bool:
    return name in PLAIN or name == CALENDAR or bool(FOR_ACCOUNT.fullmatch(name))


def _label(name: str) -> str:
    what = Path(name).stem.partition("-")[0]
    return "Your settings" if what == "config" else jsonfile.CONTENTS[what]


# --- checking and tidying one file ---


def _settings(data: dict) -> dict:
    """Only real settings: anything else in there could be private."""
    found = {}
    for key, value in data.items():
        default = config.DEFAULT_CONFIG.get(key)
        if key != "keys" and isinstance(default, dict) and isinstance(value, dict):
            value = {name: item for name, item in value.items() if name in default}
        if default is not None:
            found[key] = value
    return found


def _accounts(data: list) -> list[dict]:
    accounts = [Account(**item) for item in data]
    if any(not isinstance(v, str) for a in accounts for v in asdict(a).values()):
        raise ValueError
    return [asdict(a) for a in accounts if a.provider_id in PROVIDERS]


def _snippets(data: list) -> list[dict]:
    items = [asdict(Template(**item)) for item in data]
    if any(not isinstance(v, str) for item in items for v in item.values()):
        raise ValueError
    return items


def _rules(data: dict) -> dict:
    """The rules, all of them only practicing until the user switches them on again."""
    book = autopilot.read_book(data)
    blank = Rule()
    for rule in book.rules:
        for field in fields(Rule):
            value, default = getattr(rule, field.name), getattr(blank, field.name)
            if isinstance(default, list):
                sound = isinstance(value, list) and all(isinstance(v, str) for v in value)
            elif default is None:
                sound = value is None or isinstance(value, bool)
            else:
                sound = type(value) is type(default)
            if not sound:
                raise ValueError
        rule.on = False
    if any(not isinstance(v, str) for v in book.left_alone + book.dismissed):
        raise ValueError
    return asdict(Book(book.rules, left_alone=book.left_alone, dismissed=book.dismissed))


def _tidy(name: str, data: bytes) -> bytes:
    """What belongs in a backup of this file. Raises ValueError if it's damaged."""
    if len(data) > MAX_FILE:
        raise ValueError(f"{name} is too large")
    try:
        if name == CALENDAR:
            Calendar.from_ical(data)
            return data
        content = json.loads(data)
        kind = PLAIN.get(name, dict)
        if not isinstance(content, kind):
            raise ValueError
        if name == "config.json":
            content = _settings(content)
        elif name == "accounts.json":
            content = _accounts(content)
        elif name == "templates.json":
            content = _snippets(content)
        elif "/autopilot-" in name:
            content = _rules(content)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError) as error:
        raise ValueError(f"{name} is damaged") from error
    return json.dumps(content, indent=1).encode()


def _tidy_message(data: bytes, ident: str) -> tuple[bytes, list[str]]:
    """A message as a draft, whatever it was, and the names of its attachments."""
    saved, files = drafts.parse(data, ident)
    if saved.state != drafts.DRAFT:
        note = "This came from a backup, where it was in the outbox. It may already have been sent."
        content = json.loads(data) | {"state": drafts.DRAFT, "send_at": 0, "message_id": "", "note": note}
        data = json.dumps(content, indent=1).encode()
    return data, [f["file"] for f in files]


# --- making a backup ---


def _collect(archive: zipfile.ZipFile) -> tuple[int, list[str]]:
    """Copy everything. Returns the number of files and what had to be left out."""
    count, left_out = 0, []
    folder = config.CONFIG_DIR
    names = [*PLAIN, CALENDAR, *sorted(f"insights/{p.name}" for p in folder.glob("insights/*.json"))]
    for name in filter(_known, names):
        try:
            archive.writestr(name, _tidy(name, (folder / name).read_bytes()))
            count += 1
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            left_out.append(f"{_label(name)}, which can't be read")
    lost = 0
    for path in sorted(folder.glob("messages/*/message.json")):
        name = str(path.relative_to(folder))
        if not (match := MESSAGE.fullmatch(name)):
            continue
        for attempt in range(3):  # it may be changing right now
            try:
                raw = path.read_bytes()
                if drafts.parse(raw, match[1])[0].state == "sent":
                    break
                data, attached = _tidy_message(raw, match[1])
                found = {file: (path.parent / file).read_bytes() for file in attached}
            except (OSError, ValueError):
                if attempt == 2 and path.exists():
                    lost += 1
                continue
            for file, content in found.items():
                archive.writestr(f"messages/{match[1]}/{file}", content)
            archive.writestr(name, data)
            count += 1
            break
    if lost:
        left_out.append(f"{lost} damaged draft{'' if lost == 1 else 's'}")
    return count, left_out


def save(target: Path) -> tuple[int, list[str]]:
    """Write a backup, replacing the file if there is one. Only the user can read it."""
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    about = {"format": FORMAT, "version": config.VERSION, "made": f"{datetime.now():%Y-%m-%d %H:%M}"}
    try:
        with (
            open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file,
            zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED) as archive,
        ):
            archive.writestr(ABOUT, json.dumps(about))
            with jsonfile.locked():
                result = _collect(archive)
        if result[0]:
            os.replace(tmp, target)
        return result
    finally:
        tmp.unlink(missing_ok=True)


def _agreed(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        print(f"{question}\nNothing was changed. Add --yes to go ahead without being asked.", file=sys.stderr)
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def backup(file: str, yes: bool = False) -> int:
    target = Path(file).expanduser()
    if target.is_dir():
        target /= f"gmail-tui-{datetime.now():%Y-%m-%d}.zip"
    if target.exists() and not target.is_file():
        print(f"{target} isn't a file.", file=sys.stderr)
        return 1
    if target.exists() and not _agreed(f"{target} exists. Replace it?", yes):
        return 1
    if not config.CONFIG_DIR.exists():
        print("There is nothing to back up yet.", file=sys.stderr)
        return 1
    try:
        count, left_out = save(target)
    except OSError as error:
        print(f"Couldn't write the backup: {error}", file=sys.stderr)
        return 1
    for text in left_out:
        print(f"Left out: {text}", file=sys.stderr)
    if not count:
        print("There is nothing to back up yet.", file=sys.stderr)
        return 1
    print(
        f"Saved to {target}\n"
        "It has your settings, rules, snoozes, snippets, drafts, calendar and notes on people, not\n"
        "encrypted. Passwords, subscribed calendars and saved mail aren't in it."
    )
    return 0


# --- restoring ---


class Archive:
    """A backup file, checked completely before anything in it is used."""

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise BackupError(f"{path} isn't a file.")
        self.files: dict[str, bytes] = {}
        self.messages: dict[str, tuple[bytes, list[str]]] = {}
        try:
            self.zip = zipfile.ZipFile(path)
        except BROKEN as error:
            raise BackupError(f"{path} isn't a backup made by gmail-tui.") from error
        try:
            self._check()
        except BROKEN as error:
            raise BackupError(f"This backup is damaged or wasn't made by gmail-tui: {error}") from error

    def __enter__(self) -> "Archive":
        return self

    def __exit__(self, *_) -> None:
        self.zip.close()

    def read(self, name: str, limit: int) -> bytes:
        with self.zip.open(name) as file:
            data = file.read(limit + 1)  # the size that the archive claims may be a lie
        if len(data) > limit:
            raise ValueError("a file in it is too large")
        return data

    def _check(self) -> None:
        entries = self.zip.infolist()
        names = [entry.filename for entry in entries]
        if ABOUT not in names:
            raise ValueError("it has no description")
        about = json.loads(self.read(ABOUT, MB))
        if not isinstance(about, dict) or not isinstance(about.get("format"), int):
            raise ValueError("its description can't be read")
        if about["format"] > FORMAT:
            raise BackupError("This backup was made by a newer version of gmail-tui. Update first.")
        if len(entries) > MAX_COUNT or len(set(names)) < len(names):
            raise ValueError("it has too many files, or two with the same name")
        if sum(entry.file_size for entry in entries) > MAX_TOTAL:
            raise ValueError("it's too large")
        for entry in entries:
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if kind not in (0, stat.S_IFREG) or entry.flag_bits & 1:
                raise ValueError("it has links or locked files")
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError("it's compressed in another way")
        attachments, texts = set(), 0
        for name in names:
            if name == ABOUT:
                continue
            if match := ATTACHMENT.fullmatch(name):
                if hashlib.sha256(self.read(name, MAX_ATTACHMENT)).hexdigest() != match[2]:
                    raise ValueError("an attachment was changed")
                attachments.add((match[1], match[2]))
                continue
            message = MESSAGE.fullmatch(name)
            if not message and not _known(name):
                raise ValueError("it has files that don't belong in it")
            data = self.read(name, MAX_FILE)
            texts += len(data)
            if texts > MAX_TEXTS:
                raise ValueError("it's too large")
            if message:
                self.messages[message[1]] = _tidy_message(data, message[1])
            else:
                self.files[name] = _tidy(name, data)
        for ident, (_, attached) in self.messages.items():
            if any((ident, file) not in attachments for file in attached):
                raise ValueError("an attachment is missing")
        if "accounts.json" in self.files:
            self._keep_accounts()

    def _keep_accounts(self) -> None:
        """Accounts that were added since the backup stay."""
        restored = json.loads(self.files["accounts.json"])
        try:
            present = _accounts(json.loads((config.CONFIG_DIR / "accounts.json").read_bytes()))
        except (OSError, ValueError, TypeError, RecursionError):
            present = []
        emails = {item["email"] for item in restored}
        everyone = restored + [item for item in present if item["email"] not in emails]
        self.files["accounts.json"] = json.dumps(everyone, indent=1).encode()

    # --- putting it back ---

    def replaces(self) -> list[str]:
        """Which files are here already and aren't the same."""
        found = []
        for name, data in self.files.items():
            path = config.CONFIG_DIR / name
            if not path.exists():
                continue
            try:
                if _tidy(name, path.read_bytes()) == data and "/autopilot-" not in name:
                    continue
            except (OSError, ValueError):
                pass
            found.append(name)
        return found

    def new_messages(self) -> list[str]:
        """The ones that aren't here. Messages that are here are never changed."""
        return [i for i in self.messages if not (config.CONFIG_DIR / "messages" / i).exists()]

    def apply(self) -> None:
        for name, data in self.files.items():
            path = config.CONFIG_DIR / name
            if path.exists():
                try:
                    _tidy(name, path.read_bytes())
                except ValueError:
                    jsonfile.set_aside(path)  # it isn't in the safety copy
            jsonfile.write_private(path, data)
        if (folder := config.CONFIG_DIR / "insights").exists():
            folder.chmod(0o700)
        root = config.CONFIG_DIR / "messages"
        root.mkdir(mode=0o700, exist_ok=True)
        for ident in self.new_messages():
            data, attached = self.messages[ident]
            with tempfile.TemporaryDirectory(dir=config.CONFIG_DIR, prefix=".restore-") as staging:
                folder = Path(staging) / ident
                folder.mkdir(mode=0o700)
                for file in attached:
                    content = self.read(f"messages/{ident}/{file}", MAX_ATTACHMENT)
                    drafts.write_private(folder / file, content)
                drafts.write_private(folder / "message.json", data)
                os.rename(folder, root / ident)


def restore(file: str, yes: bool = False) -> int:
    try:
        with Archive(Path(file).expanduser()) as archive, instance.alone() as free:
            if not free:
                raise BackupError("gmail-tui is running. Quit it first, then restore the backup.")
            return _restore(archive, yes)
    except (BackupError, OSError) as error:
        print(error, file=sys.stderr)
        return 1


def _restore(archive: Archive, yes: bool) -> int:
    replaced = list(dict.fromkeys(_label(name) for name in archive.replaces()))
    safety = config.CONFIG_DIR / f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S}.zip"
    if replaced:
        print("This replaces what you have now:")
        print("\n".join(f"  {text}" for text in replaced))
        if not _agreed(f"A copy is kept first, in {safety}\nGo on?", yes):
            return 1
        save(safety)
    drafts_added = len(archive.new_messages())
    try:
        archive.apply()
    except BROKEN as error:
        kept = f" What you had is in {safety}" if replaced else ""
        raise BackupError(f"Stopped halfway: {error}.{kept}") from error
    print(f"Restored, with {drafts_added} new draft{'' if drafts_added == 1 else 's'}.")
    if any("/autopilot-" in name for name in archive.files):
        print("Mail rules only practice until you switch them on again.")
    if "accounts.json" in archive.files:
        print("Passwords aren't in backups. If an account can't connect, add it again under Accounts.")
    for text in jsonfile.notices:
        print(text)
    return 0
