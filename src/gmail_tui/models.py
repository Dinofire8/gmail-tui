"""Turning raw messages into something readable."""

import email
import email.policy
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr

from gmail_tui import links as web
from gmail_tui.htmltext import Mark, Page, html_to_text, read_html  # noqa: F401
from gmail_tui.plaintext import URL, clean, find_urls  # noqa: F401


# An address or Message-ID with nothing unusual in it. Parsing those properly is
# most of the work of loading a long list.
_NAME = r"[A-Za-z0-9]+(?: [A-Za-z0-9]+)*"
PLAIN_ADDRESS = re.compile(rf'(?:(?:{_NAME}|"{_NAME}") )?<[\w+=-]+(?:\.[\w+=-]+)*@[\w-]+(?:\.[\w-]+)+>', re.ASCII)


def _header(msg: EmailMessage, name: str) -> str:
    raw = next((value for key, value in msg.raw_items() if key.lower() == name.lower()), "")
    if PLAIN_ADDRESS.fullmatch(raw) and (raw[0] != "<" or name == "Message-ID"):
        return raw.replace('"', "")
    # The strict header parser raises on some malformed real-world headers.
    try:
        return clean(str(msg.get(name, "")))
    except Exception:
        return clean(str(raw))


def _content(part: EmailMessage) -> str:
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
    except Exception:
        pass  # unknown charset or broken encoding
    payload = part.get_payload(decode=True)
    return payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else ""


def _join_texts(texts: list[tuple[int, str, str]]) -> Page:
    """The body: every text part in order, preferring HTML where there is a choice."""
    whole = Page()
    for group in dict.fromkeys(number for number, _, _ in texts):
        plain, page = "", Page()
        for number, kind, content in texts:
            if number != group:
                continue
            if kind == "text/plain":
                plain = f"{plain}\n\n{clean(content, multiline=True)}".strip()
            else:
                page = _add(page, read_html(content))
        # Some senders put the message only in the text version, and a stub in the HTML.
        if len(plain) > 2 * len(page.text) + 200 or not page.text:
            page = Page(plain, [], page.links, page.pixels)
        whole = _add(whole, page)
    return whole


def _add(first: Page, second: Page) -> Page:
    gap = "\n\n" if first.text and second.text else ""
    shift = len(first.text) + len(gap)
    return Page(
        first.text + gap + second.text,
        first.marks + [replace(m, start=m.start + shift, end=m.end + shift) for m in second.marks],
        first.links + second.links,
        first.pixels + second.pixels,
    )


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes = field(repr=False)


@dataclass
class Email:
    uid: int = 0
    subject: str = ""
    sender: str = ""
    to: str = ""
    cc: str = ""
    reply_to: str = ""
    date: str = ""
    message_id: str = ""
    references: str = ""
    body: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    calendars: list[str] = field(default_factory=list, repr=False)  # iCalendar parts, such as invites
    marks: list[Mark] = field(default_factory=list, repr=False)  # styles over the body
    pixels: list[str] = field(default_factory=list, repr=False)  # tracking images, never loaded
    auth_results: str = ""  # the topmost header only; senders can add their own below it
    bulk: bool = False  # sent to a list, with a way to unsubscribe
    raw: bytes = field(default=b"", repr=False, compare=False)

    @classmethod
    def from_bytes(cls, raw: bytes, uid: int = 0) -> "Email":
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        texts, attachments, calendars = [], [], []
        # Versions of the same text share a number, so only one of them is shown.
        versions: dict[int, int] = {}
        for part in msg.walk():
            if part.get_content_type() == "multipart/alternative":
                for child in part.walk():
                    versions.setdefault(id(child), id(part))
        for part in msg.walk():
            if part.is_multipart():
                continue
            kind = part.get_content_type()
            try:
                filename = part.get_filename()
                attached = part.get_content_disposition() == "attachment"
            except Exception:
                filename, attached = None, False
            if kind in ("text/calendar", "application/ics"):
                calendars.append(_content(part))
            if not attached and not filename and kind in ("text/plain", "text/html"):
                texts.append((versions.get(id(part), id(part)), kind, _content(part)))
            elif attached or filename:
                attachments.append(Attachment(
                    clean(filename or "attachment"), kind, part.get_payload(decode=True) or b"",
                ))

        page = _join_texts(texts)
        links = page.links
        seen = {url for _, url in links}
        for _, _, url in find_urls(page.text):
            url = web.tidy(url)
            if url not in seen:
                seen.add(url)
                links.append(("", url))
        return cls(
            uid=uid,
            subject=_header(msg, "Subject"),
            sender=_header(msg, "From"),
            to=_header(msg, "To"),
            cc=_header(msg, "Cc"),
            reply_to=_header(msg, "Reply-To"),
            date=_header(msg, "Date"),
            message_id=_header(msg, "Message-ID"),
            references=_header(msg, "References"),
            body=page.text,
            links=list(dict.fromkeys(links)),
            attachments=attachments,
            calendars=calendars,
            marks=page.marks,
            pixels=page.pixels,
            auth_results=_header(msg, "Authentication-Results"),
            bulk="List-Unsubscribe" in msg or "List-Id" in msg,
            raw=raw,
        )


@dataclass
class Summary:
    """One row of a folder listing: headers only."""

    uid: int
    sender: str
    to: str
    subject: str
    date: datetime
    thread_key: str
    unread: bool = False
    starred: bool = False
    list_unsubscribe: str = ""
    bulk: bool = False  # sent by a list or a machine

    @classmethod
    def from_headers(
        cls, uid: int, raw: bytes, flags: set[str], date: datetime, thread_id: str | None
    ) -> "Summary":
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        ids = re.findall(
            r"<[^<>\s]+>",
            " ".join(_header(msg, h) for h in ("References", "In-Reply-To", "Message-ID")),
        )
        return cls(
            uid=uid,
            sender=_header(msg, "From"),
            to=_header(msg, "To"),
            subject=_header(msg, "Subject"),
            date=date,
            thread_key=thread_id or (ids[0] if ids else f"uid:{uid}"),
            unread="\\seen" not in flags,
            starred="\\flagged" in flags,
            list_unsubscribe=_header(msg, "List-Unsubscribe"),
            bulk=bool(
                msg.get("List-Unsubscribe") or msg.get("List-Id")
                or _header(msg, "Precedence").lower() in ("bulk", "list", "junk")
                # Not "auto-replied": an out-of-office answer still comes from a person.
                or _header(msg, "Auto-Submitted").lower().startswith("auto-generated")
            ),
        )


@dataclass
class Thread:
    """Messages of one conversation, newest first."""

    key: str
    messages: list[Summary]

    @property
    def latest(self) -> Summary:
        return self.messages[0]

    @property
    def uids(self) -> list[int]:
        return [m.uid for m in self.messages]

    @property
    def unread(self) -> bool:
        return any(m.unread for m in self.messages)

    @property
    def starred(self) -> bool:
        return any(m.starred for m in self.messages)


def group_threads(messages: list[Summary]) -> list[Thread]:
    threads: dict[str, list[Summary]] = {}
    for message in sorted(messages, key=lambda m: (m.date, m.uid), reverse=True):
        threads.setdefault(message.thread_key, []).append(message)
    return [Thread(key, items) for key, items in threads.items()]


def display_name(address: str) -> str:
    name, addr = parse_sender(address)
    return name or addr or address


def parse_sender(value: str) -> tuple[str, str]:
    """Name and address, also when the name has brackets the parser won't take."""
    name, address = parseaddr(value)
    if not address and (match := re.fullmatch(r"\s*(.*?)\s*<([^<>\s]+@[^<>\s]+)>\s*", value)):
        name, address = match[1].strip('"'), match[2]
    return name, address


def split_addresses(*fields: str) -> list[tuple[str, str]]:
    return [(name, addr) for name, addr in getaddresses([f for f in fields if f]) if addr]
