"""Understanding what is typed in the search box."""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from gmail_tui import config
from gmail_tui.models import clean

COLUMNS = {"from": "sender", "to": "recipient", "subject": "subject"}
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
UNITS = {"d": "day", "w": "week", "m": "month", "y": "year"}
TOKEN = re.compile(r'([A-Za-z]+):(?:"([^"]*)"?|(\S*))|"([^"]*)"?|(\S+)')
RECENT = 10


# --- dates ---


def _month(year: int, month: int) -> tuple[date, date]:
    following = date(year + month // 12, month % 12 + 1, 1)
    return date(year, month, 1), following


def _back(today: date, count: int, unit: str) -> tuple[date, date]:
    if unit in ("day", "week"):
        day = today - timedelta(days=count * (7 if unit == "week" else 1))
        return day, day + timedelta(days=1)
    months = today.year * 12 + today.month - 1 - count * (12 if unit == "year" else 1)
    year, month = months // 12, months % 12 + 1
    last = (_month(year, month)[1] - timedelta(days=1)).day
    day = date(year, month, min(today.day, last))
    return day, day + timedelta(days=1)


def _index(word: str, names: tuple[str, ...], full: tuple[str, ...]) -> int | None:
    for index, name in enumerate(names):
        if len(word) >= 3 and word.startswith(name) and full[index].startswith(word):
            return index
    return None


FULL_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
)
FULL_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def parse_date(text: str, today: date | None = None) -> tuple[date, date] | None:
    """The first day of what was named, and the first day after it."""
    try:
        return _parse_date(" ".join(text.lower().replace(",", " ").split()), today or date.today())
    except (ValueError, OverflowError):
        return None


def _parse_date(text: str, today: date) -> tuple[date, date] | None:
    day = timedelta(days=1)
    if text == "today":
        return today, today + day
    if text == "yesterday":
        return today - day, today
    if match := re.fullmatch(r"(this|last) (week|month|year)", text):
        last = match[1] == "last"
        if match[2] == "week":
            start = today - timedelta(days=today.weekday() + 7 * last)
            return start, start + 7 * day
        if match[2] == "year":
            return date(today.year - last, 1, 1), date(today.year - last + 1, 1, 1)
        start = today.replace(day=1)
        return _month(*(((start - day).year, (start - day).month) if last else (start.year, start.month)))
    if match := re.fullmatch(r"(\d+|an?) ?(d|w|m|y|days?|weeks?|months?|years?)(?: ago)?", text):
        count = int(match[1]) if match[1].isdecimal() else 1
        return _back(today, count, UNITS[match[2][0]])
    if match := re.fullmatch(r"(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?", text):
        year, month, number = (int(part) if part else 0 for part in match.groups())
        if number:
            start = date(year, month, number)
            return start, start + day
        return _month(year, month) if match[2] else (date(year, 1, 1), date(year + 1, 1, 1))

    words = text.split()
    last = len(words) == 2 and words[0] == "last"
    if len(words) == 1 or last:
        weekday = _index(words[-1], DAYS, FULL_DAYS)
        if weekday is not None:
            ago = (today.weekday() - weekday) % 7
            start = today - timedelta(days=ago or 7 * last)
            return start, start + day
    # A month, with a day or a year in any order.
    month = number = year = 0
    for word in words:
        index = _index(word, MONTHS, FULL_MONTHS)
        if index is not None and not month:
            month = index + 1
        elif re.fullmatch(r"\d{4}", word) and not year:
            year = int(word)
        elif (match := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?", word)) and not number:
            number = int(match[1])
        else:
            return None
    if not month:
        return None
    guess = year or today.year
    if not year and date(guess, month, number or 1) > today:
        guess -= 1
    if number:
        start = date(guess, month, number)
        return start, start + day
    return _month(guess, month)


# --- queries ---


@dataclass(frozen=True)
class Term:
    text: str
    column: str = ""  # sender, recipient, subject, or anywhere
    exact: bool = False  # quoted, so the last word isn't just a beginning


@dataclass
class Query:
    terms: list[Term] = field(default_factory=list)
    attachment: bool = False
    unread: bool | None = None
    starred: bool | None = None
    folder: str = ""
    after: date | None = None  # from the start of this day
    before: date | None = None  # up to the start of this day
    problems: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (
            self.terms or self.attachment or self.folder or self.after or self.before
            or self.unread is not None or self.starred is not None
        )


def parse(text: str, today: date | None = None) -> Query:
    query = Query()
    tokens = list(TOKEN.finditer(clean(text)))
    index = 0
    while index < len(tokens):
        match = tokens[index]
        index += 1
        name = (match[1] or "").lower()
        quoted = match[2] is not None or match[4] is not None
        value = (match[2] if match[2] is not None else match[3]) or ""
        if name in COLUMNS:
            if value.strip():
                query.terms.append(Term(value, COLUMNS[name], quoted))
        elif name in ("before", "after", "on"):
            # Dates can be several words, so take as many as make sense.
            found = parse_date(value, today)
            if not quoted:
                for count in (3, 2, 1):
                    words = tokens[index:index + count]
                    if len(words) == count and all(w[5] for w in words):
                        longer = parse_date(" ".join([value, *(w[5] for w in words)]), today)
                        if longer:
                            found = longer
                            index += count
                            break
            if found:
                if name != "before":
                    query.after = found[0]
                if name != "after":
                    query.before = found[1] if name == "on" else found[0]
            elif value:
                query.problems.append(f"“{value}” isn't a date I know")
        elif name == "has":
            if value.lower().startswith("attach"):
                query.attachment = True
            elif value and not "attachment".startswith(value.lower()):
                query.problems.append("only has:attachment works")
        elif name == "is":
            state = value.lower()
            if state in ("unread", "read"):
                query.unread = state == "unread"
            elif state in ("starred", "unstarred"):
                query.starred = state == "starred"
            elif state and not any(
                s.startswith(state) for s in ("unread", "read", "starred", "unstarred")
            ):
                query.problems.append("is: takes unread, read or starred")
        elif name == "in":
            query.folder = value
        else:
            word = match[4] if match[4] is not None else match[0]
            if word.strip():
                query.terms.append(Term(word, exact=quoted))
    return query


# --- for the server ---


def to_gmail(query: Query) -> str:
    names = {column: name for name, column in COLUMNS.items()}
    parts = []
    for term in query.terms:
        text = term.text.replace('"', " ").strip()
        text = f'"{text}"' if term.exact or " " in text else text
        parts.append(f"{names[term.column]}:{text}" if term.column else text)
    if query.attachment:
        parts.append("has:attachment")
    if query.unread is not None:
        parts.append("is:unread" if query.unread else "is:read")
    if query.starred is not None:
        parts.append("is:starred" if query.starred else "-is:starred")
    if query.after:
        parts.append(f"after:{query.after:%Y/%m/%d}")
    if query.before:
        parts.append(f"before:{query.before:%Y/%m/%d}")
    return " ".join(parts)


def to_imap(query: Query) -> list[tuple[str, str]]:
    """SEARCH keys and their text. Attachments can't be asked for."""
    names = {"sender": "FROM", "recipient": "TO", "subject": "SUBJECT", "": "TEXT"}
    keys = [(names[term.column], term.text) for term in query.terms]
    if query.unread is not None:
        keys.append(("UNSEEN" if query.unread else "SEEN", ""))
    if query.starred is not None:
        keys.append(("FLAGGED" if query.starred else "UNFLAGGED", ""))
    for key, day in (("SINCE", query.after), ("BEFORE", query.before)):
        if day:
            keys.append((key, f"{day.day}-{MONTHS[day.month - 1].title()}-{day.year}"))
    return keys or [("ALL", "")]


# --- recent and saved searches ---


def _path():
    return config.CONFIG_DIR / "searches.json"


def _read() -> dict:
    try:
        data = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def load_searches(email: str) -> tuple[list[str], list[str]]:
    """The account's saved searches and its recent ones."""
    entry = _read().get(email)
    entry = entry if isinstance(entry, dict) else {}
    lists = (entry.get("saved"), entry.get("recent"))
    saved, recent = (
        [t for t in items if isinstance(t, str)] if isinstance(items, list) else []
        for items in lists
    )
    return saved, recent


def _store(email: str, saved: list[str], recent: list[str]) -> None:
    data = _read()
    data[email] = {"saved": saved, "recent": recent}
    _write(data)


def remember(email: str, text: str) -> None:
    saved, recent = load_searches(email)
    if text not in saved:
        _store(email, saved, [text, *(t for t in recent if t != text)][:RECENT])


def toggle_saved(email: str, text: str) -> bool:
    """Save a search, or stop saving it. Returns whether it is saved now."""
    saved, recent = load_searches(email)
    if text in saved:
        _store(email, [t for t in saved if t != text], [text, *recent][:RECENT])
        return False
    _store(email, [*saved, text], [t for t in recent if t != text])
    return True


def drop(email: str, text: str) -> None:
    saved, recent = load_searches(email)
    _store(email, [t for t in saved if t != text], [t for t in recent if t != text])


def forget(email: str, recent_only: bool = False) -> None:
    data = _read()
    if email not in data:
        return
    if recent_only:
        _store(email, load_searches(email)[0], [])
    else:
        del data[email]
        _write(data)
