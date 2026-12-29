"""Laying out an open conversation: what to show, what to fold away, and link numbers."""

import re
from bisect import bisect_left
from collections.abc import Collection
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from rich.style import Style
from rich.text import Text

from gmail_tui import links as web
from gmail_tui.codes import find_code
from gmail_tui.models import Attachment, Email, display_name
from gmail_tui.plaintext import find_urls
from gmail_tui.safety import Report, xray

COLORS = {"accent": "#a855f7", "warning": "#ffb454", "code": "#7fd962"}
LIGHT_COLORS = {"accent": "#7c3aed", "warning": "#9a5b00", "code": "#2e7d32"}
WORDS_A_MINUTE = 220
SHORT_QUOTE = 2  # lines; an answer often needs these to make sense
LONG_URL = 60

ATTRIBUTION = re.compile(r"^(on|am|le|el|il|op|den|em)\b.{5,250}:$", re.I)
OUTLOOK = re.compile(r"^-{3,} ?original message ?-{3,}$", re.I)


def file_size(item: Attachment) -> str:
    return f"{max(1, round(len(item.data) / 1024)):,} KB"


@dataclass
class Block:
    kind: str  # text, quote or signature
    start: int
    end: int


def split_body(body: str, forwarded: bool = False) -> list[Block]:
    """Divide a body into what was written and what came along with it."""
    lines = body.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    kinds = ["text"] * len(lines)

    i = 0
    while i < len(lines):
        if lines[i].startswith(">"):
            end = i
            for j in range(i, len(lines)):
                if lines[j].startswith(">"):
                    end = j
                elif lines[j].strip():
                    break
            begin = _attribution(lines, i)
            if end - i >= SHORT_QUOTE:
                kinds[begin:end + 1] = ["quote"] * (end + 1 - begin)
            i = end + 1
        elif not forwarded and (OUTLOOK.match(lines[i].strip()) or _outlook_header(lines, i)):
            kinds[i:] = ["quote"] * (len(lines) - i)
            break
        elif lines[i].rstrip() == "--":
            end = i
            while end + 1 < len(lines) and not lines[end + 1].startswith(">") and (
                not ATTRIBUTION.match(lines[end + 1])
            ):
                end += 1
            if end - i <= 15:
                kinds[i:end + 1] = ["signature"] * (end + 1 - i)
            i = end + 1
        else:
            i += 1

    if not any(kind == "text" and line.strip() for kind, line in zip(kinds, lines)):
        return [Block("text", 0, len(body))]
    blocks: list[Block] = []
    for i, kind in enumerate(kinds):
        end = min(len(body), starts[i] + len(lines[i]))
        if blocks and blocks[-1].kind == kind:
            blocks[-1].end = end
        else:
            blocks.append(Block(kind, starts[i], end))
    return blocks


def _attribution(lines: list[str], quote: int) -> int:
    """Where "On Monday, Sam wrote:" begins, if that leads into a quote."""
    above = quote - 1
    while above >= 0 and not lines[above].strip() and quote - above < 3:
        above -= 1
    if above >= 0 and ATTRIBUTION.match(lines[above].strip()):
        return above
    if above > 0 and ATTRIBUTION.match(f"{lines[above - 1]} {lines[above]}".strip()):
        return above - 1  # wrapped onto two lines
    return quote


def _outlook_header(lines: list[str], i: int) -> bool:
    if not lines[i].startswith("From: "):
        return False
    names = {line.partition(":")[0].lower() for line in lines[i + 1:i + 7]}
    return bool(names & {"sent", "date"}) and "subject" in names


def minutes(text: str) -> int:
    """Reading time. Scripts without spaces are counted by character."""
    dense = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff]", text))
    return round(len(re.findall(r"\w+", text)) / WORDS_A_MINUTE + dense / 400)


def short_when(date: str) -> str:
    try:
        when = parsedate_to_datetime(date)
    except (ValueError, TypeError, IndexError):
        return date
    return f"{when:%b} {when.day}, {when:%H:%M}"


def _topic(subject: str) -> str:
    return re.sub(r"^((re|fwd?|aw|sv)\s*:\s*)+", "", subject, flags=re.I).strip().lower()


class Reading:
    """An open conversation, newest first, and which parts of it are unfolded."""

    def __init__(
        self, emails: list[Email], omitted: int = 0, provider: str = "",
        unread: Collection[int] = (),
    ) -> None:
        self.emails = emails
        self.omitted = omitted
        self.links: list[tuple[str, str]] = []  # number 1 is first
        self.numbers: dict[str, int] = {}
        for email in emails:
            for label, url in email.links:
                if url not in self.numbers:
                    self.links.append((label, url))
                    self.numbers[url] = len(self.links)
        self.reports: list[Report] = [xray(email, provider) for email in emails]
        self.codes = [find_code(email) for email in emails]
        self.blocks = [
            split_body(e.body, bool(re.match(r"(fwd?|wg|tr)\s*:", e.subject, re.I))) for e in emails
        ]
        self.minutes = [
            minutes("".join(e.body[b.start:b.end] for b in blocks if b.kind == "text"))
            for e, blocks in zip(emails, self.blocks)
        ]
        self.unfolded = {0} | {i for i, email in enumerate(emails) if email.uid in unread}
        self.quotes = False
        self.starts: list[int] = [0] * len(emails)  # where each message begins in the text
        self.plain = ""

    @property
    def foldable(self) -> bool:
        return any(b.kind != "text" for i in self.unfolded for b in self.blocks[i])

    def code(self) -> str | None:
        """The newest one-time code in the conversation."""
        return next((code for code in self.codes if code), None)

    def render(self, colors: dict[str, str] = COLORS, everything: bool = False) -> Text:
        text = Text()
        for i, email in enumerate(self.emails):
            shown = everything or i in self.unfolded
            if i:
                before = everything or i - 1 in self.unfolded
                text.append("\n" + "━" * 40 + "\n\n" if shown or before else "", "dim")
            self.starts[i] = len(text)
            if shown:
                self._message(text, i, colors, everything or self.quotes)
            else:
                line = " ".join(email.body[:300].split())[:80]
                fold = Style(meta={"@click": f"screen.unfold({i})"})
                text.append(f"▸ {display_name(email.sender) or 'Unknown sender'}", fold + Style(bold=True))
                text.append(f"  {short_when(email.date)}  {line}\n", fold + Style(dim=True))
        if self.omitted:
            text.append(
                f"\n{self.omitted} older messages in this conversation aren't shown.", "dim italic"
            )
        self.plain = text.plain
        return text

    def _message(self, text: Text, i: int, colors: dict[str, str], everything: bool) -> None:
        from gmail_tui.tui.screens.invite import banner

        email, report = self.emails[i], self.reports[i]
        if not i or _topic(email.subject) != _topic(self.emails[0].subject):
            text.append(f"{email.subject or '(no subject)'}\n", "bold")
        for label, value in (
            ("From", email.sender), ("To", email.to), ("Cc", email.cc), ("Date", email.date),
        ):
            if value:
                text.append(f"{label}: ", "dim")
                text.append(f"{value}\n", "bold" if i and label == "From" else "")
        for item in email.attachments:
            text.append(f"📎 {item.filename} ({file_size(item)})\n", "italic")
        text.append_text(banner(email))
        if report.notable:
            text.append(f"⚠ {report.verdict}", f"bold {colors['warning']}")
            text.append("  X explains\n", "dim")
        if code := self.codes[i]:
            text.append("\n  One-time code  ", "dim")
            text.append(f" {code} ", f"bold reverse {colors['code']}")
            text.append("  y copies it. Never tell it to anyone.\n", "dim")
        notes = []
        if self.minutes[i]:
            notes.append(f"{self.minutes[i]} min read")
        if report.trackers:
            notes.append(f"{report.trackers} tracker{'s' * (report.trackers != 1)} blocked")
        if notes:
            text.append(" · ".join(notes) + "\n", "dim italic")
        text.append("\n")
        if not email.body:
            text.append("(no text in this message)\n")
            return
        self._body(text, i, colors, everything)

    def _body(self, text: Text, i: int, colors: dict[str, str], everything: bool) -> None:
        email, blocks = self.emails[i], self.blocks[i]
        body = Text(email.body)
        for mark in email.marks:
            body.stylize(_style(mark.style, colors), mark.start, mark.end)
        for block in blocks:
            if block.kind != "text":
                body.stylize("dim", block.start, block.end)
        for match in re.finditer(r"^>.*$", email.body, re.M):
            body.stylize("dim", *match.span())

        edits = self._edits(email, self.reports[i], colors)
        cuts = sorted({
            0, len(email.body), *(b.start for b in blocks), *(b.end for b in blocks),
            *(e[0] for e in edits), *(e[1] for e in edits),
        })
        pieces = body.divide(cuts[1:-1])

        def copy(start: int, end: int) -> None:
            for piece in pieces[bisect_left(cuts, start):bisect_left(cuts, end)]:
                text.append_text(piece)

        for block in blocks:
            if block.kind == "text" or everything:
                position = block.start
                for start, end, new, style in edits:
                    if not block.start <= start <= block.end or start < position:
                        continue
                    copy(position, start)
                    text.append(new, style)
                    position = end
                copy(position, block.end)
                text.append("\n")
            else:
                count = sum(bool(line.strip()) for line in email.body[block.start:block.end].split("\n"))
                name = "signature" if block.kind == "signature" else f"{count} quoted lines"
                if not text.plain.endswith("\n\n"):
                    text.append("\n")
                text.append(
                    f"▸ {name}, o to show\n", Style(dim=True, italic=True, meta={"@click": "screen.quotes"})
                )

    def _edits(
        self, email: Email, report: Report, colors: dict[str, str]
    ) -> list[tuple[int, int, str, str]]:
        """Link numbers to insert, and long bare addresses to shorten."""
        edits = []
        body = email.body
        tables = [m for m in email.marks if m.style == "table"]
        links = sorted((m for m in email.marks if m.style == "link"), key=lambda m: m.start)
        covered = [(m.start, m.end) for m in links]
        style = _style("link", colors)

        def number(url: str, end: int) -> tuple[int, int, str, str] | None:
            if url not in self.numbers:
                return None
            label = f"[{self.numbers[url]}]"
            if url in report.misleading:
                return end, end, f"[{self.numbers[url]} → {report.misleading[url]}]", f"bold {colors['warning']}"
            room = 0
            if any(t.start <= end < t.end for t in tables):  # keep the columns lined up
                while room < len(label) and body[end + room:end + room + 1] == " ":
                    room += 1
            return end, end + room, label, "dim"

        for mark in links:
            edits.append(number(mark.url, mark.end))
        position = 0
        for start, end, url in find_urls(body):
            while position < len(covered) and covered[position][1] <= start:
                position += 1
            inside = position < len(covered) and covered[position][0] <= start
            if end - start > LONG_URL:
                edits.append((start, end, url[:LONG_URL - 1] + "…", style))
            elif not inside:
                edits.append((start, end, url, style))
            if not inside:
                edits.append(number(web.tidy(url), end))
        return sorted((e for e in edits if e), key=lambda e: (e[0], e[1]))


def _style(name: str, colors: dict[str, str]) -> str:
    return {
        "link": f"underline {colors['accent']}", "code": colors["code"], "table": "",
        "h1": f"bold {colors['accent']}", "h2": f"bold {colors['accent']}",
    }.get(name, "bold" if name.startswith("h") else name)


def render_thread(emails: list[Email], omitted: int) -> Text:
    return Reading(emails, omitted).render()
