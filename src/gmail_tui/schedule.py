"""Understanding when to send something, written the way people say it."""

import re
from datetime import datetime, timedelta

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = (
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
)
TIMES = {
    "morning": (8, 0), "noon": (12, 0), "midday": (12, 0), "lunch": (12, 0), "afternoon": (13, 0),
    "evening": (18, 0), "tonight": (20, 0), "night": (20, 0), "midnight": (0, 0),
}
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
UNIT = r"(minutes?|mins?|m|hours?|hrs?|hr|h|days?|d|weeks?|w)"
HELP = "Try “in 2 hours”, “tomorrow 8am” or “mon 9:00”."


def _duration(text: str) -> int | None:
    """Seconds in “in 2 hours”, “1h30m” or “half an hour”."""
    text = text.removeprefix("in ").strip()
    text = re.sub(r"^half an? hour$", "30 m", text)
    text = re.sub(r"^an? ", "1 ", text)
    pattern = rf"(\d+(?:\.\d+)?)\s*{UNIT}"
    if not re.fullmatch(rf"{pattern}(?:\s*(?:and|,)?\s*{pattern})*", text):
        return None
    return round(sum(float(n) * UNITS[unit[0]] for n, unit in re.findall(pattern, text)))


def _named(word: str, names: tuple[str, ...]) -> int | None:
    if len(word) < 3:
        return None
    return next((i for i, name in enumerate(names) if name.startswith(word)), None)


def _clock(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?", text)
    if not match:
        return None
    hour, minute = int(match[1]), int(match[2] or 0)
    if match[3]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match[3] == "pm" else 0)
    return (hour, minute) if hour < 24 and minute < 60 else None


def _day(text: str, now: datetime) -> tuple[datetime, int] | None:
    """The day a phrase names, and how far apart its repeats are (0 for a fixed date)."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if text in ("today", "tonight", "this"):
        return today, 0
    if text in ("tomorrow", "tmrw", "tmr", "tom"):
        return today + timedelta(days=1), 0
    if text == "next week":
        return today + timedelta(days=7 - today.weekday()), 0
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text):
        return datetime(*map(int, match.groups())), 0
    words = text.replace(",", " ").split()
    following = len(words) == 2 and words[0] in ("next", "this", "on")
    if following or len(words) == 1:
        index = _named(words[-1], DAYS)
        if index is None:
            return None
        ahead = (index - today.weekday()) % 7
        if words[0] == "next" and not ahead:
            ahead = 7
        return today + timedelta(days=ahead), 7
    if len(words) in (2, 3):
        for month_word, day_word in (words[:2], words[1::-1]):
            month = _named(month_word, MONTHS)
            number = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?", day_word)
            if month is None or not number or (words[2:] and not re.fullmatch(r"\d{4}", words[2])):
                continue
            if len(words) == 3:
                return datetime(int(words[2]), month + 1, int(number[1])), 0
            date = datetime(today.year, month + 1, int(number[1]))
            return (date.replace(year=date.year + 1) if date < today else date), 0
    return None


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """Raises ValueError with a readable message."""
    now = now or datetime.now()
    text = " ".join(text.lower().split())
    if not text:
        raise ValueError(HELP)
    seconds = _duration(text)
    if seconds is not None:
        if seconds > 5 * 366 * 86400:
            raise ValueError("That's too far away.")
        return datetime.fromtimestamp(now.timestamp() + seconds)

    text = re.sub(r"(\d)\s+(am|pm)\b", r"\1\2", text)
    words = [w for w in text.split() if w not in ("at", "the", "in")]
    if not words:
        raise ValueError(HELP)
    clock = _clock(words[-1]) or TIMES.get(words[-1])
    if clock is None:  # “8am tomorrow”
        first = TIMES.get(words[0]) or _clock(words[0])
        if first and not words[0].isdigit():
            clock, words = first, [*words[1:], words[0]]
    if clock and len(words) == 1 and words[0] != "tonight":
        if words[0].isdigit():
            raise ValueError("Add am or pm, or write it like 9:00.")
        when = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if when <= now:
            when += timedelta(days=1)
    else:
        try:
            # “dec 31” ends in something that also looks like an hour.
            found = _day(" ".join(words), now)
            if found:
                clock = None
            elif clock:
                found = _day(" ".join(words[:-1]), now)
        except ValueError:
            raise ValueError("There's no such date.") from None
        if not found:
            raise ValueError(f"That isn't a time I understand. {HELP}")
        day, repeat = found
        hour, minute = clock or (TIMES["tonight"] if words[-1] == "tonight" else (8, 0))
        if words[0] == "tonight" and hour < 5:
            day += timedelta(days=1)
        when = day.replace(hour=hour, minute=minute)
        if when <= now and repeat:
            when += timedelta(days=repeat)
        if when <= now:
            raise ValueError("That time has already passed.")
    # Clock changes can skip a time; show the one that will really be used.
    return datetime.fromtimestamp(when.timestamp())


def describe(when: datetime) -> str:
    return f"{when:%A, %B} {when.day}, {when.year} at {when:%H:%M}"


def short(when: datetime) -> str:
    now = datetime.now()
    if when.date() == now.date():
        return f"today {when:%H:%M}"
    if when.date() == (now + timedelta(days=1)).date():
        return f"tomorrow {when:%H:%M}"
    year = "" if when.year == now.year else f", {when.year}"
    return f"{when:%a %b} {when.day}{year} {when:%H:%M}"


def span(seconds: float) -> str:
    """A rough length of time, such as “14 hours”."""
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds} second{'' if seconds == 1 else 's'}"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    if minutes < 24 * 60:
        hours, left = divmod(minutes, 60)
        if hours >= 6:
            return f"{round(minutes / 60)} hours"
        text = f"{hours} hour{'' if hours == 1 else 's'}"
        return f"{text} {left} min" if left else text
    days = round(minutes / 1440)
    return f"{days} day{'' if days == 1 else 's'}"
