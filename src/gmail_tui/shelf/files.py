"""Files in mail: what each one is, and which of them are the same."""

import email
import email.policy
import hashlib
import mimetypes
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from email.message import Message
from email.utils import parseaddr
from pathlib import PurePath

from gmail_tui.client import Folder
from gmail_tui.models import Summary, clean, display_name
from gmail_tui.shelf import sniff

ALL, EMBEDDED, MINE = "All", "Embedded", "From me"
PICTURES, DOCUMENTS, SHEETS, ARCHIVES, CALENDAR, OTHER = KINDS = (
    "Pictures", "Documents", "Sheets", "Archives", "Calendar", "Other"
)
VIEWS = (ALL, *KINDS, MINE, EMBEDDED)
SORTS = ("newest", "biggest", "name")

EXTENSIONS = {
    PICTURES: "png jpg jpeg jpe gif webp bmp tif tiff heic heif avif svg ico psd raw cr2 nef dng",
    DOCUMENTS: "pdf doc docx docm dot dotx odt rtf txt md markdown pages ppt pptx pptm pps ppsx odp key epub html htm tex",
    SHEETS: "csv tsv xls xlsx xlsm xlsb ods numbers",
    ARCHIVES: "zip rar 7z gz tgz tar bz2 xz zst cab",
    CALENDAR: "ics ical vcs ifb",
}
BY_EXTENSION = {end: kind for kind, ends in EXTENSIONS.items() for end in ends.split()}
SMALL_PICTURE = 30 * 1024  # logos and icons that belong to the text of a message
MAX_DEPTH = 40
MAX_PARTS = 1000


@dataclass
class File:
    name: str
    content_type: str
    size: int  # in bytes; for files that weren't downloaded, worked out from `encoded`
    encoded: int  # its size inside the message
    section: str  # where it is in the message, the way IMAP counts
    encoding: str = ""
    digest: str = ""  # only known once the content has been seen
    inline: bool = False

    @property
    def extension(self) -> str:
        return PurePath(self.name).suffix[1:].lower()

    @property
    def kind(self) -> str:
        known = BY_EXTENSION.get(self.extension)
        if known or self.extension in sniff.RUNS:  # whatever a program says it is
            return known or OTHER
        if self.content_type.startswith("image/"):
            return PICTURES
        if self.content_type == "text/calendar":
            return CALENDAR
        guessed = mimetypes.guess_extension(self.content_type) or ""
        return BY_EXTENSION.get(guessed[1:], OTHER)

    @property
    def embedded(self) -> bool:
        return self.inline and self.kind == PICTURES and self.size < SMALL_PICTURE


def readable_size(size: int) -> str:
    if size < 1000:
        return f"{size} B"
    for unit in ("KB", "MB"):
        size /= 1024
        if size < 999.5:
            return f"{size:.1f} {unit}" if size < 10 else f"{size:,.0f} {unit}"
    return f"{size / 1024:,.1f} GB"


# --- looking inside a downloaded message ---


def sections(message: Message) -> Iterator[tuple[str, Message]]:
    """Every part that isn't just a container, with its IMAP section number."""
    waiting = [("", message, 0)]
    count = 0
    while waiting and count < MAX_PARTS:
        section, part, depth = waiting.pop()
        count += 1
        if part.get_content_maintype() == "multipart" and part.is_multipart() and depth < MAX_DEPTH:
            children = [
                (f"{section}.{n}" if section else str(n), child, depth + 1)
                for n, child in enumerate(part.get_payload(), 1)
            ]
            waiting += reversed(children)
        else:
            yield section or "1", part


def fallback_name(content_type: str) -> str:
    if content_type == "message/rfc822":
        return "message.eml"
    return "attachment" + (mimetypes.guess_extension(content_type) or "")


def content(part: Message) -> bytes:
    if part.is_multipart():  # a message in a message
        inner = part.get_payload(0)
        try:
            return inner.as_bytes()
        except Exception:  # some malformed headers can't be written back
            return str(inner.get_payload()).encode("utf-8", "replace")
    return part.get_payload(decode=True) or b""


def _about(section: str, part: Message) -> File | None:
    kind = part.get_content_type()
    try:
        name, disposition = part.get_filename(), part.get_content_disposition()
    except Exception:  # as in models: the strict parser raises on some real headers
        name, disposition = None, None
    if not name and disposition != "attachment":
        return None
    data = content(part)
    payload = part.get_payload()
    return File(
        clean(name or "") or fallback_name(kind), kind, len(data),
        len(payload) if isinstance(payload, str) else len(data), section,
        str(part.get("Content-Transfer-Encoding", "")).strip().lower()[:20],
        hashlib.sha256(data).hexdigest(), disposition != "attachment",
    )


def _parse(raw: bytes) -> Message:
    return email.message_from_bytes(raw, policy=email.policy.default)


def files_in(raw: bytes) -> list[File]:
    return [file for section, part in sections(_parse(raw)) if (file := _about(section, part))]


def content_at(raw: bytes, section: str) -> bytes | None:
    return next((content(part) for found, part in sections(_parse(raw)) if found == section), None)


# --- on the shelf ---


@dataclass(eq=False)
class Entry:
    """One file in one message of one account."""

    file: File
    message: Summary
    folder: Folder
    client: object = field(repr=False)
    copies: list[tuple[str, int]] = field(default_factory=list)  # every place the message is in

    @property
    def account(self) -> str:
        return self.client.account.email

    @property
    def key(self) -> tuple:
        return self.account, self.folder.name, self.message.uid, self.file.section

    @property
    def place(self) -> tuple:
        """The message it's in."""
        return self.key[:3]

    @property
    def mine(self) -> bool:
        return (
            self.folder.role == "sent"
            or parseaddr(self.message.sender)[1].lower() == self.account.lower()
        )

    @property
    def sender(self) -> str:
        return "You" if self.mine else display_name(self.message.sender)

    @property
    def date(self) -> datetime:
        return self.message.date

    @property
    def view(self) -> str:
        """Where it's listed besides All."""
        return EMBEDDED if self.file.embedded else MINE if self.mine else self.file.kind

    def matches(self, words: list[str]) -> bool:
        file, message = self.file, self.message
        text = f"{file.name} {file.kind} {message.sender} {message.to} {message.subject}".casefold()
        return all(word in text for word in words)


@dataclass(eq=False)
class Pile:
    """The same file, however often it was sent. Newest first."""

    entries: list[Entry]

    @property
    def top(self) -> Entry:
        return self.entries[0]

    @property
    def size(self) -> int:
        """What all of it takes up."""
        return sum(e.file.size for e in self.entries)

    @property
    def certain(self) -> bool:
        """Whether the contents were compared, not just the names and sizes."""
        first = self.top.file.digest
        return bool(first) and all(e.file.digest == first for e in self.entries)


def pile_up(entries: list[Entry], group: bool = True) -> list[Pile]:
    """Put identical files together. Files that weren't downloaded count as identical
    if they have the same name and exactly the same size."""
    entries = sorted(entries, key=lambda e: (e.date, e.message.uid), reverse=True)
    if not group:
        return [Pile([e]) for e in entries]
    piles: list[Pile] = []
    by_digest: dict[str, Pile] = {}
    by_look: dict[tuple, Pile] = {}
    # Those with a known content first, so the others can join them.
    for entry in sorted(entries, key=lambda e: not e.file.digest):
        file = entry.file
        look = (file.name.casefold(), file.encoded)
        pile = by_digest.get(file.digest) if file.digest else by_look.get(look)
        if pile is None:
            pile = Pile([])
            piles.append(pile)
        pile.entries.append(entry)
        if file.digest:
            by_digest[file.digest] = pile
        by_look.setdefault(look, pile)
    for pile in piles:
        pile.entries.sort(key=lambda e: (e.date, e.message.uid), reverse=True)
    return piles


def arrange(piles: list[Pile], sort: str) -> list[Pile]:
    piles = sorted(piles, key=lambda p: p.top.date, reverse=True)
    if sort == "biggest":
        piles.sort(key=lambda p: p.size, reverse=True)
    elif sort == "name":
        piles.sort(key=lambda p: p.top.file.name.casefold())
    return piles
