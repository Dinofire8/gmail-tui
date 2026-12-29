"""Understanding events typed as plain text, like "lunch with Sam fri 1pm for 90m"."""

import calendar
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from dateutil.relativedelta import relativedelta
from dateutil.rrule import rrulestr

from gmail_tui.calendar.events import DAY, Event, later
from gmail_tui.calendar.words import CODES, until_text

GONE = "\0"  # stands in for text that has been understood
WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)(?:days?|s(?:days?)?|nesdays?|r?s?(?:days?)?|urdays?)?"
MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "other": 2, "second": 2, "half an": 0.5,
}
COUNT = r"\d+(?:\.\d+)?|half an|" + "|".join(k for k in NUMBERS if " " not in k)
MERIDIEM = r"(?:am|pm|a\.m\.|p\.m\.)"
CLOCK = rf"(?:noon|midday|midnight|\d{{1,2}}(?:[:.]\d\d)?\s?{MERIDIEM}(?!\w)|\d{{1,2}}:\d\d(?!\d)|\d{{1,2}}h\d\d)"
PARTS = {"morning": time(9), "afternoon": time(14), "evening": time(18), "night": time(19)}
# What may follow a bare hour, so that "at 12 Main St" stays an address.
AFTER_HOUR = (
    rf"(?=\s*(?:$|[,;{GONE}]|(?:for|on|at|with|in|every|until|today|tomorrow|tonight|next|this|"
    rf"{WEEKDAY}|{MONTH})\b))"
)


@dataclass
class Parsed:
    event: Event | None = None
    problem: str = ""  # what is still missing or wrong
    guessed: str = ""  # a choice made for the user that they should check
    spans: list[tuple[int, int, str]] = field(default_factory=list)  # understood parts of the text


class _Reader:
    """Takes recognised pieces out of the text while keeping every position."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.spans: list[tuple[int, int, str]] = []

    def take(self, pattern: str, kind: str, last: bool = False) -> re.Match | None:
        found = list(re.finditer(rf"(?<![\w@.]){pattern}(?!\w)", self.text, re.IGNORECASE))
        if not found:
            return None
        match = found[-1 if last else 0]
        self.cut(match.start(), match.end(), kind)
        return match

    def cut(self, start: int, end: int, kind: str) -> None:
        self.text = self.text[:start] + GONE * (end - start) + self.text[end:]
        self.spans.append((start, end, kind))


def _number(text: str) -> float:
    return NUMBERS[text.lower()] if text.lower() in NUMBERS else float(text)


def _weekday(text: str) -> int:
    return ("mon", "tue", "wed", "thu", "fri", "sat", "sun").index(text[:3].lower())


def _month(text: str) -> int:
    return [m.lower() for m in calendar.month_abbr].index(text[:3].lower())


def _clock(text: str, pm: bool | None = None) -> tuple[time, bool]:
    """A time of day, and whether morning or afternoon had to be guessed."""
    text = text.lower().strip()
    if text in ("noon", "midday"):
        return time(12), False
    if text == "midnight":
        return time(0), False
    match = re.match(r"(\d{1,2})(?:[:.h](\d\d))?\s*([ap])?", text)
    hour, minute, half = int(match[1]), int(match[2] or 0), match[3]
    guessed = False
    if half:
        if not 1 <= hour <= 12:
            raise ValueError(f"{text} isn't a time.")
        hour = hour % 12 + (12 if half == "p" else 0)
    elif pm is not None and 1 <= hour <= 12:
        hour = hour % 12 + (12 if pm else 0)
    elif 1 <= hour <= 6 and not match[1].startswith("0"):
        hour, guessed = hour + 12, True  # few people mean 3 in the morning
    if hour > 23 or minute > 59:
        raise ValueError(f"{text} isn't a time.")
    return time(hour, minute), guessed


def _duration(reader: _Reader) -> timedelta | None:
    hours = r"(?:h|hrs?|hours?)"
    minutes = r"(?:m|mins?|minutes?)"
    for pattern in (
        rf"for\s+({COUNT})\s*{hours}(?:\s*(?:and\s+)?(\d+)\s*{minutes}?)?",
        rf"(\d+(?:\.\d+)?)\s*{hours}(?:\s*(?:and\s+)?(\d+)\s*{minutes}?)?",
    ):
        if match := reader.take(pattern, "time"):
            return timedelta(hours=_number(match[1]), minutes=int(match[2] or 0))
    if match := reader.take(r"for\s+(?:an?\s+)?hour\s+and\s+a\s+half", "time"):
        return timedelta(minutes=90)
    match = reader.take(rf"for\s+(\d+)\s*{minutes}", "time") or reader.take(
        r"(\d+)\s*(?:mins?|minutes?)", "time"
    )
    return timedelta(minutes=int(match[1])) if match else None


def _repeat(reader: _Reader) -> tuple[str, bool]:
    """A recurrence rule without its end, and whether it names its own days."""
    days = rf"{WEEKDAY}(?:\s*(?:,|and|&|/|,\s*and)\s*{WEEKDAY})*"
    names = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "last": -1}
    if match := reader.take(
        rf"every\s+({'|'.join(names)})\s+({WEEKDAY})(?:\s+of\s+(?:the|each|every)\s+month)?", "repeat"
    ):
        return f"FREQ=MONTHLY;BYDAY={names[match[1].lower()]}{CODES[_weekday(match[2])]}", True
    if match := reader.take(
        r"(?:every\s+month|monthly)\s+on\s+the\s+(\d{1,2})(?:st|nd|rd|th)?", "repeat"
    ) or reader.take(r"every\s+(\d{1,2})(?:st|nd|rd|th)(?:\s+of\s+(?:the|each|every)\s+month)?", "repeat"):
        if not 1 <= int(match[1]) <= 31:
            raise ValueError("A month has at most 31 days.")
        return f"FREQ=MONTHLY;BYMONTHDAY={int(match[1])}", True
    if reader.take(r"(?:(?:every|each)\s+(?:weekday|workday|work\s?day)s?|on\s+weekdays|weekdays)", "repeat"):
        return "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", True
    if reader.take(r"(?:every\s+weekend|on\s+weekends|weekends)", "repeat"):
        return "FREQ=WEEKLY;BYDAY=SA,SU", True
    if match := reader.take(rf"(?:every|each)\s+(other\s+)?({days})", "repeat"):
        found = sorted({_weekday(d) for d in re.findall(WEEKDAY, match[2], re.IGNORECASE)})
        interval = "INTERVAL=2;" if match[1] else ""
        return f"FREQ=WEEKLY;{interval}BYDAY={','.join(CODES[d] for d in found)}", True
    if match := reader.take(
        rf"(?:every|each)\s+(?:({COUNT})\s+)?(day|week|month|year)s?", "repeat"
    ):
        interval = int(_number(match[1])) if match[1] else 1
        if not 1 <= interval <= 999:
            raise ValueError("Check how often it repeats.")
        freq = {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}[match[2].lower()]
        return f"FREQ={freq}" + (f";INTERVAL={interval}" if interval > 1 else ""), False
    if match := reader.take(r"every\s+(morning|afternoon|evening|night)", "repeat"):
        # Leave the word behind so it still gives the time.
        start = match.start(1)
        reader.text = reader.text[:start] + match[1] + reader.text[match.end():]
        return "FREQ=DAILY", False
    words = {
        "daily": "DAILY", "weekly": "WEEKLY", "biweekly": "WEEKLY;INTERVAL=2",
        "fortnightly": "WEEKLY;INTERVAL=2", "monthly": "MONTHLY", "yearly": "YEARLY",
        "annually": "YEARLY",
    }
    if match := reader.take("(" + "|".join(words) + ")", "repeat"):
        return f"FREQ={words[match[1].lower()]}", False
    return "", False


def _make_date(year: str | None, month: int, day: int, today: date) -> date:
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        for ahead in range(9):  # 29 February may be years away
            try:
                found = date(today.year + ahead, month, day)
            except ValueError:
                continue
            if found >= today:
                return found
    except ValueError:
        pass
    raise ValueError("That date doesn't exist.")


def _date(reader: _Reader, today: date) -> tuple[date | None, date | None, str]:
    """The first day, the last day if a range was given, and any guess made."""
    year = r"(?:,?\s*(20\d\d))?"
    on = r"(?:(?:on|from|by)\s+)?(?:the\s+)?"
    th = r"(?:st|nd|rd|th)?"
    to = r"\s*(?:-|–|to|until)\s*"
    if match := reader.take(rf"{on}(20\d\d)-(\d\d?)-(\d\d?)(?:{to}(20\d\d)-(\d\d?)-(\d\d?))?", "date"):
        first = _make_date(match[1], int(match[2]), int(match[3]), today)
        last = _make_date(match[4], int(match[5]), int(match[6]), today) if match[4] else None
        return first, last, ""
    if match := reader.take(
        rf"{on}({MONTH})\.?\s+(\d{{1,2}}){th}(?:{to}(?:({MONTH})\.?\s+)?(\d{{1,2}}){th}(?![:\d]|\s?{MERIDIEM}))?{year}", "date"
    ):
        first = _make_date(match[5], _month(match[1]), int(match[2]), today)
        last = _make_date(match[5], _month(match[3] or match[1]), int(match[4]), first) if match[4] else None
        return first, last, ""
    if match := reader.take(
        rf"{on}(\d{{1,2}}){th}(?:{to}(\d{{1,2}}){th})?\s+(?:of\s+)?({MONTH}){year}", "date"
    ):
        first = _make_date(match[4], _month(match[3]), int(match[1]), today)
        last = _make_date(match[4], _month(match[3]), int(match[2]), first) if match[2] else None
        return first, last, ""
    if match := reader.take(rf"{on}(\d{{1,2}})/(\d{{1,2}})(?:/(\d\d|20\d\d))?", "date"):
        month, day = int(match[1]), int(match[2])
        guess = "" if month > 12 or month == day else f"Read {month}/{day} as month/day."
        if month > 12:
            month, day = day, month
        return _make_date(match[3], month, day, today), None, guess if day <= 12 else ""
    if reader.take(r"(?:the\s+)?day\s+after\s+tomorrow", "date"):
        return today + 2 * DAY, None, ""
    if reader.take(r"(?:tomorrow|tmrw|tmr|tomorow)", "date"):
        return today + DAY, None, ""
    if reader.take(r"today", "date"):
        return today, None, ""
    if match := reader.take(rf"in\s+({COUNT})\s+(day|week|month|year)s?", "date"):
        count = int(_number(match[1]))
        try:
            return today + relativedelta(**{match[2].lower() + "s": count}), None, ""
        except (OverflowError, ValueError):
            raise ValueError("That date doesn't exist.") from None
    if match := reader.take(rf"(?:on\s+)?(this|next|coming)\s+({WEEKDAY})", "date"):
        day = _weekday(match[2])
        if match[1].lower() == "next":  # the one in the coming calendar week
            found = today - today.weekday() * DAY + (7 + day) * DAY
            return found, None, f"“Next” means {found:%A} of next week." if (found - today).days > 7 else ""
        return today + (day - today.weekday()) % 7 * DAY, None, ""
    if match := reader.take(r"next\s+(week|month|year)", "date"):
        return today + relativedelta(**{match[1].lower() + "s": 1}), None, ""
    if match := reader.take(rf"(?:on\s+)?{WEEKDAY}", "date", last=True):
        name = re.search(WEEKDAY + "$", match[0], re.IGNORECASE)[0]
        return today + (_weekday(name) - today.weekday()) % 7 * DAY, None, ""
    if match := reader.take(r"(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)", "date"):
        day = int(match[1])
        for ahead in range(12):
            first = today.replace(day=1) + relativedelta(months=ahead)
            if 1 <= day <= calendar.monthrange(first.year, first.month)[1] and first.replace(day=day) >= today:
                return first.replace(day=day), None, ""
        raise ValueError("That date doesn't exist.")
    return None, None, ""


@dataclass
class _Times:
    start: time | None = None
    end: time | None = None
    guessed: bool = False
    tonight: bool = False


def _time(reader: _Reader) -> _Times:
    found = _Times()
    part = reader.take(r"(?:(?:in\s+the|this|at)\s+)?(morning|afternoon|evening|night)", "time") if re.search(
        rf"{GONE}\s*(?:morning|afternoon|evening|night)\b|\b(?:this|in the|at)\s+(?:morning|afternoon|evening|night)\b",
        reader.text, re.IGNORECASE,
    ) else None
    word = part[1].lower() if part else None
    if reader.take(r"tonight", "time"):
        word, found.tonight = "night", True
    elif part and part[0].lower().startswith("this"):
        found.tonight = True
    pm = None if word is None else word != "morning"

    to = r"\s*(?:-|–|to|until|till|til)\s*"
    bare = r"\d{1,2}(?:[:.]\d\d)?"
    match = (
        reader.take(rf"(?:(?:from|at)\s+)?({CLOCK}){to}({CLOCK}|{bare})", "time")
        or reader.take(rf"(?:(?:from|at)\s+)?({bare}){to}({CLOCK})", "time")
        or reader.take(rf"(?:from|between)\s+({bare})(?:{to}|\s+and\s+)({bare})", "time")
    )
    if match:
        found.end, found.guessed = _clock(match[2], pm)
        marked = re.fullmatch(CLOCK, match[1], re.IGNORECASE) and not re.fullmatch(bare, match[1])
        if marked:
            found.start, _ = _clock(match[1])
            if re.fullmatch(bare, match[2]):  # "1pm-3", "11am-1"
                near = [_clock(match[2], half)[0] for half in (False, True)] if int(
                    re.match(r"\d+", match[2])[0]) <= 12 else [found.end]
                found.end = min(near, key=lambda t: (_minutes(t) - _minutes(found.start) - 1) % 1440)
                found.guessed = False
        elif int(re.match(r"\d+", match[1])[0]) <= 12 and re.search("[ap]", match[2], re.IGNORECASE):
            # "1-2pm" and "11-1pm": the start is the closest one before the end.
            near = [_clock(match[1], half)[0] for half in (False, True)]
            found.start = min(near, key=lambda t: (_minutes(found.end) - _minutes(t) - 1) % 1440)
        else:
            found.start, found.guessed = _clock(match[1], pm)
            if found.end < found.start and _minutes(found.end) < 720 and not match[2].startswith("0"):
                found.end = time(found.end.hour + 12, found.end.minute)  # "from 9 to 5"
        return found
    match = reader.take(rf"(?:(?:at|from|@)\s*)?({CLOCK})", "time") or reader.take(
        rf"(?:at|from|@)\s*(\d{{1,2}}){AFTER_HOUR}", "time"
    )
    if match:
        found.start, found.guessed = _clock(match[1], pm)
    elif word:
        found.start = PARTS[word]
        found.guessed = True
    return found


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _title(text: str) -> tuple[str, str]:
    """What's left over: the title, and the place if there is one."""
    place = ""
    if match := re.search(rf"(?:^|(?<=[\s{GONE}]))(?:at\s+|@\s*)([^{GONE}]+)", text, re.IGNORECASE):
        place = " ".join(match[1].split()).strip(" ,;-")
        text = text[:match.start()] + GONE + text[match.end():]
    words = " ".join(text.replace(GONE, " ").split()).strip(" ,;-–")
    while trimmed := re.sub(r"(?:^(?:on|at|from|and)\s+|\s+(?:on|at|from|for|by|and|starting|,)$)", "", words, flags=re.I):
        if trimmed == words:
            break
        words = trimmed.strip(" ,;-–")
    return words[:1].upper() + words[1:], place


def parse(text: str, now: datetime, remind: int | None = None, on: date | None = None) -> Parsed:
    """Read an event. `now` is an aware local time that relative dates count from,
    and `on` is the day to use if the text doesn't name one."""
    result = Parsed()
    reader = _Reader(text)
    result.spans = reader.spans
    try:
        _parse(text, now, remind, on, reader, result)
    except (ValueError, OverflowError) as error:
        result.event = None
        result.problem = str(error) if isinstance(error, ValueError) else "That date is too far away."
    return result


def _parse(
    text: str, now: datetime, remind: int | None, on: date | None, reader: _Reader, result: Parsed
) -> None:
    zone, today = now.tzinfo, now.date()
    if not text.strip():
        result.problem = "Say what and when."
        return
    quoted = re.search(r'"([^"]+)"|“([^”]+)”', text)
    if quoted:
        reader.cut(quoted.start(), quoted.end(), "title")
    link = re.search(r"https?://\S+", reader.text)
    if link:
        reader.cut(link.start(), link.end(), "place")

    rule, own_days = _repeat(reader)
    until, times = None, 0
    if rule:
        if match := reader.take(r"(?:for\s+)?(\d+)\s+times", "repeat"):
            times = int(match[1])
            if not 1 <= times <= 9999:
                raise ValueError("Check how many times it repeats.")
        elif match := reader.take(rf"for\s+({COUNT})\s+(day|week|month|year)s?", "repeat"):
            until = {match[2].lower() + "s": int(_number(match[1]))}
        elif match := re.search(r"\b(?:until|till|til)\s+(?!\d{1,2}(?::\d\d|\s?[ap]m))", reader.text, re.I):
            rest = _Reader(reader.text)
            rest.text = GONE * match.end() + rest.text[match.end():]
            until = _date(rest, today)[0]
            if until:
                end = max(e for _, e, _ in rest.spans)
                reader.cut(match.start(), end, "repeat")

    days_long = None
    soon = reader.take(rf"in\s+({COUNT})\s*(min|minute|hour|hr)s?", "time")
    duration = _duration(reader)
    if not rule and (match := reader.take(rf"for\s+({COUNT})\s+(day|week)s?", "date")):
        days_long = int(_number(match[1])) * (7 if match[2].lower() == "week" else 1)
    day, last, guess = _date(reader, today)
    clock = _time(reader)
    result.guessed = guess
    if day is None and on and on != today and not soon and not clock.tonight:
        day = on

    title, place = _title(reader.text)
    if quoted:
        title = quoted[1] or quoted[2]
    if place and (at := text.find(place)) >= 0:
        reader.spans.append((at, at + len(place), "place"))
    if link:
        place = f"{place} {link[0]}".strip()

    if soon:
        minutes = _number(soon[1]) * (60 if soon[2].lower().startswith("h") else 1)
        start = later(now.replace(second=0, microsecond=0), timedelta(minutes=minutes))
    elif clock.start is not None:
        start = datetime.combine(day or today, clock.start, zone)
        if day is None and not clock.tonight and not rule and start < now:
            start = datetime.combine(today + DAY, clock.start, zone)
        elif day == today and start < now and re.search(
            rf"\b{WEEKDAY}\b", _taken(text, reader.spans, "date"), re.I
        ):
            start = datetime.combine(today + 7 * DAY, clock.start, zone)  # said on a Friday: next Friday
    elif rule or any(kind == "date" for _, _, kind in reader.spans):
        start = day or today
    else:
        result.problem = "When is it? Add a day or a time, such as fri 1pm."
        return
    # Reading the clock back catches times that the change to summer time skips.
    if isinstance(start, datetime):
        start = start.astimezone(UTC).astimezone(zone)

    if rule:
        if own_days:
            start = _first(rule, start, now)
        elif day is None and isinstance(start, datetime) and start < now:
            start = datetime.combine(today + DAY, clock.start, zone)
        if times:
            rule += f";COUNT={times}"
        elif until:
            final = until if isinstance(until, date) else (
                _day(start) + relativedelta(**until) - DAY
            )
            if final < _day(start):
                raise ValueError("It would stop repeating before it starts.")
            rule += ";" + until_text(final, start)

    if isinstance(start, datetime):
        if clock.end is not None:
            end = datetime.combine(last or start.date(), clock.end, zone)
            if end <= start:
                end = datetime.combine(start.date() + DAY, clock.end, zone)
        else:
            if last:
                raise ValueError("Give the end time too, or leave out the times.")
            end = later(start, timedelta(hours=1) if duration is None else duration)
        if clock.guessed and not result.guessed:
            result.guessed = f"Assumed {start:%H:%M}. Add am or pm if that's wrong."
    else:
        if duration is not None:
            raise ValueError("What time does it start?")
        end = last + DAY if last else start + (days_long or 1) * DAY
        if end <= start:
            raise ValueError("It ends before it starts.")
    result.event = Event(
        title=title, start=start, end=end, location=place, rrule=rule,
        remind=remind if isinstance(start, datetime) else None,
    )
    if not title:
        result.problem = "What is it? Add a name."


def _taken(text: str, spans: list[tuple[int, int, str]], kind: str) -> str:
    return " ".join(text[a:b] for a, b, k in spans if k == kind)


def _day(value: date) -> date:
    return value.date() if isinstance(value, datetime) else value


def _first(rule: str, start: date, now: datetime) -> date:
    """The first day that fits the rule, so "every weekday" doesn't start on a Sunday."""
    timed = isinstance(start, datetime)
    naive = start.replace(tzinfo=None) if timed else datetime.combine(start, time())
    after = max(naive, now.replace(tzinfo=None)) if timed else naive
    # "Every other Tuesday" starts on the next one, not the one after.
    found = rrulestr(re.sub(r";INTERVAL=\d+", "", rule), dtstart=naive).after(after, inc=True)
    if found is None:
        raise ValueError("That never happens.")
    return found.replace(tzinfo=start.tzinfo) if timed else found.date()


def find_when(text: str, now: datetime) -> tuple[date, date] | None:
    """The first line of a message that gives a day and a time, or else just a day."""
    fallback = None
    for line in text.splitlines()[:200]:
        if line.startswith(">") or not line.strip():
            continue
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Z])", line[:500]):
            reader = _Reader(part)
            try:
                duration = _duration(reader)
                day, _, _ = _date(reader, now.date())
                clock = _time(reader)
            except (ValueError, OverflowError):
                continue
            if day and clock.start is not None:
                start = datetime.combine(day, clock.start, now.tzinfo)
                end = datetime.combine(day, clock.end, now.tzinfo) if clock.end else None
                if end is None or end <= start:
                    end = later(start, duration or timedelta(hours=1))
                return start, end
            if day and fallback is None:
                fallback = day, day + DAY
    return fallback


def find_date(text: str, now: datetime) -> date | None:
    """A date for "go to", such as "next fri", "3 mar" or "in 2 weeks"."""
    try:
        return _date(_Reader(text), now.date())[0]
    except (ValueError, OverflowError):
        return None
