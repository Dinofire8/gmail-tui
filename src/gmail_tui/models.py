"""Turning raw messages into something readable."""

import email
import email.policy
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

URL = re.compile(r"https?://[^\s<>\"\u201c\u201d]+")


def clean(text: str, multiline: bool = False) -> str:
    """Drop control and invisible characters so mail can't touch the terminal."""
    if multiline:
        text = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    else:
        text = " ".join(text.split())
    return "".join(
        c for c in text
        if (c == "\n" and multiline)
        or c == "\u200d"  # joins emoji
        or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co")
    )


class _HTMLText(HTMLParser):
    SKIP = {"script", "style", "head", "title", "template"}
    BLOCK = {
        "p", "div", "tr", "table", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
        "blockquote", "section", "article", "header", "footer", "pre",
    }
    PARAGRAPH = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "table", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.skip = 0
        self.pre = 0
        self.href: str | None = None
        self.link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "body":
            self.skip = 0  # an unclosed <head> must not swallow the message
        elif tag in self.SKIP:
            self.skip += 1
        elif tag == "br":
            self.out.append("\n")
        elif tag == "li":
            self.out.append("\n• ")
        elif tag == "hr":
            self.out.append("\n" + "─" * 40 + "\n")
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "a":
            self.end_link()
            self.href = attrs.get("href") or ""
        elif tag == "img" and attrs.get("alt"):
            self.handle_data(attrs["alt"])
        if tag in self.BLOCK:
            self.out.append("\n\n" if tag in self.PARAGRAPH else "\n")
        if tag == "pre":
            self.pre += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "a":
            self.end_link()
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
        if tag in self.BLOCK:
            self.out.append("\n\n" if tag in self.PARAGRAPH else "\n")

    def end_link(self):
        if self.href and self.href.lower().startswith(("http://", "https://")):
            text = " ".join("".join(self.link_text).split())
            self.links.append((text, self.href.strip()))
        self.href = None
        self.link_text = []

    def handle_data(self, data):
        if self.skip:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
        self.out.append(data)
        if self.href is not None:
            self.link_text.append(data)


def html_to_text(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Return readable text and the (label, url) links found in it."""
    parser = _HTMLText()
    parser.feed(html)
    parser.close()
    parser.end_link()
    text = clean("".join(parser.out), multiline=True)
    lines = [re.sub(r"[ \xa0]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip(), parser.links


def _header(msg: EmailMessage, name: str) -> str:
    # The strict header parser raises on some malformed real-world headers.
    try:
        return clean(str(msg.get(name, "")))
    except Exception:
        for key, value in msg.raw_items():
            if key.lower() == name.lower():
                return clean(str(value))
        return ""


def _content(part: EmailMessage) -> str:
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
    except Exception:
        pass  # unknown charset or broken encoding
    payload = part.get_payload(decode=True)
    return payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else ""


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

    @classmethod
    def from_bytes(cls, raw: bytes, uid: int = 0) -> "Email":
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        plain, html, attachments, calendars = [], [], [], []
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
                (plain if kind == "text/plain" else html).append(_content(part))
            elif attached or filename:
                attachments.append(Attachment(
                    clean(filename or "attachment"), kind, part.get_payload(decode=True) or b"",
                ))

        body = clean("\n\n".join(plain), multiline=True).strip()
        html_body, links = html_to_text("\n".join(html)) if html else ("", [])
        body = body or html_body
        seen = {url for _, url in links}
        for url in URL.findall(body):
            url = url.rstrip(".,;:!?)]}'*")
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
            body=body,
            links=list(dict.fromkeys(links)),
            attachments=attachments,
            calendars=calendars,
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
