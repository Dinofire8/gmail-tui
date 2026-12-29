"""What to show of a file. Nothing is opened, run or unpacked."""

import csv
from dataclasses import dataclass, field

from icalendar import Calendar

from gmail_tui.calendar import events, words
from gmail_tui.calendar.events import from_component
from gmail_tui.htmltext import html_to_text
from gmail_tui.models import Email, clean
from gmail_tui.shelf import picture, sniff
from gmail_tui.shelf.files import readable_size
from gmail_tui.shelf.picture import Picture

MAX_TEXT = 200_000  # characters
MAX_LINES = 2000
MAX_MARKDOWN = 60_000
MAX_HTML = 500_000
MAX_CALENDAR = 256 * 1024
MAX_ROWS, MAX_COLUMNS, MAX_CELL = 200, 40, 200
MAX_FILES = 500
MAX_EVENTS = 50
PICTURES = {"png", "jpeg", "gif", "webp", "bmp"}


@dataclass
class Preview:
    look: str = "facts"  # or picture, text, markdown, table, files or events
    label: str = ""  # what it is, going by its content
    warnings: list[str] = field(default_factory=list)
    facts: list[tuple[str, str]] = field(default_factory=list)
    note: str = ""  # what isn't shown, or why
    text: str = ""
    rows: list[list[str]] = field(default_factory=list)
    picture: Picture | None = None


def to_text(data: bytes) -> str:
    limit = 4 * MAX_TEXT
    data = data[:limit]
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        if len(data) == limit and error.start > limit - 4:  # cut in the middle of a character
            return data[:error.start].decode("utf-8-sig")
        return data.decode("cp1252", "replace")


def preview(name: str, content_type: str, data: bytes) -> Preview:
    found = sniff.family(data)
    result = Preview(label=sniff.LABELS[found], warnings=sniff.warnings(name, data))
    if found == "empty":
        result.note = "The file is empty."
        return result
    end = sniff.extension(name)
    try:
        if found in PICTURES:
            _picture(result, data)
        elif found == "zip":
            _files(result, data)
        elif found == "calendar":
            _events(result, data)
        elif found == "html" and end not in ("md", "txt", "csv"):
            result.look = "text"
            result.text = _shorten(result, html_to_text(to_text(data)[:MAX_HTML])[0])
            result.note = result.note or "Only the text of this page is shown."
        elif end == "eml" or content_type == "message/rfc822":
            _message(result, data)
        elif found in sniff.TEXTS:
            _text(result, end, content_type, to_text(data))
    except Exception:  # a file can hold anything
        result.look, result.note = "facts", "This file can't be shown here."
    if result.look == "facts" and not result.note:
        result.note = "There's no preview for this kind of file."
    return result


def _shorten(result: Preview, text: str, limit: int = MAX_TEXT) -> str:
    lines = clean(text[:limit], multiline=True).split("\n")
    if len(text) > limit or len(lines) > MAX_LINES:
        result.note = "Only the start is shown."
    return "\n".join(line[:2000] for line in lines[:MAX_LINES])


def _text(result: Preview, end: str, content_type: str, text: str) -> None:
    if end in ("csv", "tsv") or content_type in ("text/csv", "text/tab-separated-values"):
        if _table(result, text):
            return
    result.look = "text"
    if (end in ("md", "markdown") or content_type == "text/markdown") and len(text) <= MAX_MARKDOWN:
        result.look = "markdown"
    result.text = _shorten(result, text)


def _table(result: Preview, text: str) -> bool:
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(",;\t|", key=first.count)
    rows, more = [], False
    try:
        for row in csv.reader(text[:MAX_TEXT].splitlines(), delimiter=delimiter):
            if len(rows) > MAX_ROWS:
                more = True
                break
            if row:
                rows.append([clean(cell[:MAX_CELL]) for cell in row[:MAX_COLUMNS]])
    except csv.Error:
        return False
    if not rows or max(map(len, rows)) < 2:
        return False
    width = max(map(len, rows))
    result.look = "table"
    result.rows = [row + [""] * (width - len(row)) for row in rows]
    if more or len(text) > MAX_TEXT:
        result.note = f"Only the first {len(rows) - 1} rows are shown."
    return True


def _picture(result: Preview, data: bytes) -> None:
    try:
        result.picture = picture.read(data)
    except picture.Unreadable as error:
        result.note = str(error)
        return
    result.look = "picture"
    result.facts.append(("Pixels", f"{result.picture.width:,} × {result.picture.height:,}"))
    if result.picture.animated:
        result.note = "It moves. This is the first frame."


def _files(result: Preview, data: bytes) -> None:
    archive = sniff.open_zip(data)
    if archive is None:
        result.note = "The list of files in it is damaged or too long to show."
        return
    inside = [i for i in archive.infolist() if not i.is_dir()]
    total = sum(i.file_size for i in inside)
    result.look = "files"
    result.rows = [[clean(i.filename), readable_size(i.file_size)] for i in inside[:MAX_FILES]]
    result.facts += [("Holds", f"{len(inside):,} file{'' if len(inside) == 1 else 's'}, {readable_size(total)} unpacked")]
    if any(i.flag_bits & 1 for i in inside):
        result.facts.append(("Locked", "A password is needed to unpack it"))
    if total > 100 * 1024 * 1024 and total > 200 * len(data):
        result.warnings.append(
            f"It unpacks to {readable_size(total)}, which is suspiciously much for its size."
        )
    if len(inside) > MAX_FILES:
        result.note = f"Only the first {MAX_FILES} files are shown."
    elif not inside:
        result.note = "There's nothing in it."


def _events(result: Preview, data: bytes) -> None:
    if len(data) > MAX_CALENDAR:
        result.note = "This calendar is too large to show here."
        return
    today = events.now().date()
    found = Calendar.from_ical(to_text(data)).walk("VEVENT")
    for component in found[:MAX_EVENTS]:
        event = from_component(component)
        about = [words.when(event.start, event.end, today)]
        if event.rrule:
            about.append(f"↻ {words.repeats(event.rrule, today)}")
        if event.location:
            about.append(f"at {event.location}")
        result.rows.append([words.titled(event.title), *about])
    result.look = "events"
    if not found:
        result.look, result.note = "facts", "There are no events in it."
    elif len(found) > MAX_EVENTS:
        result.note = f"Only {MAX_EVENTS} of {len(found):,} events are shown."


def _message(result: Preview, data: bytes) -> None:
    message = Email.from_bytes(data)
    result.look, result.label = "text", "saved message"
    result.facts += [(k, v) for k, v in (
        ("Subject", message.subject), ("Written by", message.sender), ("Written", message.date),
    ) if v]
    result.text = _shorten(result, message.body)
