"""Turning "tomorrow" or "fri 3pm" into an exact time, and back."""

import re
from datetime import datetime, time, timedelta

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]
PARTS = {
    "morning": time(8), "noon": time(12), "afternoon": time(14),
    "evening": time(19), "night": time(19), "tonight": time(19),
}
MORNING = PARTS["morning"]
UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
FURTHEST = timedelta(days=366 * 5)


def _index(word: str, names: list[str]) -> int | None:
    if len(word) < 3:
        return None
    return next((i for i, name in enumerate(names) if name.startswith(word)), None)


def _month_start(now: datetime) -> datetime:
    first = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    return datetime.combine(first, MORNING)


def _clock(text: str) -> time | None:
    match = re.fullmatch(r"(\d{1,2})(?::(\d\d))? ?(am|pm)?", text)
    if not match or not (match[2] or match[3]):  # a bare number could be a date
        return None
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3] == "pm" else 0)
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _day(text: str, now: datetime) -> datetime | None:
    """Midnight of the day that was named."""
    today = datetime.combine(now, time())
    if text == "today":
        return today
    if text in ("tomorrow", "tmr", "tom"):
        return today + timedelta(days=1)
    if text in ("weekend", "this weekend"):
        return today + timedelta(days=(5 - now.weekday()) % 7 or 7)
    if text == "next week":
        return today + timedelta(days=7 - now.weekday())
    if text == "next month":
        return datetime.combine(_month_start(now), time())
    weekday = _index(text.removeprefix("next ").removeprefix("on "), DAYS)
    if weekday is not None:
        return today + timedelta(days=(weekday - now.weekday()) % 7 or 7)
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
        year, month, day = map(int, match.groups())
        return datetime(year, month, day)
    match = re.fullmatch(r"([a-z]+) (\d{1,2})", text) or re.fullmatch(r"(\d{1,2}) ([a-z]+)", text)
    if match:
        name, number = sorted(match.groups(), key=str.isdigit)
        month = _index(name, MONTHS)
        if month is not None:
            date = datetime(now.year, month + 1, int(number))
            return date if date >= today else date.replace(year=now.year + 1)
    return None


def _parse(text: str, now: datetime) -> datetime | None:
    amount = re.fullmatch(
        r"(?:in )?(\d{1,4}|an?) ?(m|h|d|w)(?:in|ins|inute|inutes|r|rs|our|ours|ay|ays|k|ks|eek|eeks)?", text
    )
    if amount:
        count = 1 if amount[1].startswith("a") else int(amount[1])
        when = datetime.fromtimestamp(now.timestamp()) + timedelta(**{UNITS[amount[2]]: count})
        return datetime.combine(when, MORNING) if amount[2] in "dw" else when
    clock = PARTS.get(text) or _clock(text)
    if clock:
        when = datetime.combine(now, clock)
        return when if when > now or text == "tonight" else when + timedelta(days=1)
    if day := _day(text, now):
        return day + timedelta(hours=MORNING.hour)
    words = text.replace(" at ", " ").split()
    for split in range(1, len(words)):
        day = _day(" ".join(words[:split]), now)
        rest = " ".join(words[split:])
        clock = PARTS.get(rest) or _clock(rest)
        if day and clock:
            return datetime.combine(day, clock)
    return None


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """Raises ValueError with a readable message if it isn't a future time."""
    now = now or datetime.now()
    try:
        when = _parse(" ".join(text.lower().replace(",", " ").split()), now)
    except (ValueError, OverflowError):  # such as February 30
        when = None
    if when is None:
        raise ValueError("Try “tomorrow 9am”, “fri”, “2h” or “jan 5”")
    if when <= now:
        raise ValueError(f"{exact(when, now)} has already passed")
    if when - now > FURTHEST:
        raise ValueError("That's more than five years away")
    return when.replace(second=0, microsecond=0) if when - now > timedelta(minutes=1) else when


def presets(now: datetime | None = None) -> list[tuple[str, datetime]]:
    now = now or datetime.now()
    soon = (now + timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    choices = [("In a few hours", soon)] if soon.date() == now.date() else []
    names = ["tonight", "tomorrow", "this weekend", "next week", "next month"]
    for name in names:
        try:
            when = parse_when(name, now)
        except ValueError:
            continue  # tonight has started
        if name == "this weekend" and now.weekday() >= 5:
            name = "next weekend"
        if when not in [other for _, other in choices]:
            choices.append((name.capitalize(), when))
    return sorted(choices, key=lambda choice: choice[1])


def exact(when: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    year = f" {when.year}" if when.year != now.year else ""
    return f"{when:%a} {when:%b} {when.day}{year}, {when:%H:%M}"


def away(when: datetime, now: datetime | None = None) -> str:
    """How far off a time is: "in 3 hours", "2 days ago"."""
    seconds = (when - (now or datetime.now())).total_seconds()
    minutes = round(abs(seconds) / 60)
    if minutes < 1:
        return "now"
    for size, unit in ((60 * 24, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            count = round(minutes / size)
            break
    text = f"{count} {unit}{'' if count == 1 else 's'}"
    return f"in {text}" if seconds > 0 else f"{text} ago"
