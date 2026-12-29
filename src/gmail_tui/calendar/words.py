"""Describing dates and events in plain language."""

import re
from datetime import UTC, date, datetime, time, timedelta

from dateutil.rrule import rrulestr

from gmail_tui.calendar.events import DAY, Occurrence, all_day, instant, localize

CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
WEEKDAYS = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
ICONS = (
    ("birthday|bday", "🎂"), ("lunch|brunch", "🍜"), ("dinner|supper", "🍝"), ("breakfast", "🥐"),
    ("coffee|tea", "☕"), ("drinks?|pub|bar|beer", "🍻"), ("party|celebration", "🎉"),
    ("flight|fly|airport", "🛫"), ("train|metro", "🚆"), ("drive|car|garage", "🚗"),
    ("trip|vacation|holidays?|travel", "🌴"), ("hotel", "🏨"),
    ("gym|workout|training|weights", "💪"), ("run|jog|marathon|race", "🏃"), ("yoga|meditation", "🧘"),
    ("swim", "🏊"), ("bike|cycling|ride", "🚴"), ("hike|walk", "🥾"),
    ("football|soccer|match", "⚽"), ("tennis|padel", "🎾"),
    ("dentist", "🦷"), ("doctor|gp|clinic|physio|checkup", "🩺"), ("vet|dog", "🐕"), ("cat", "🐈"),
    ("haircut|barber", "💈"), ("movie|film|cinema", "🎬"), ("concert|gig|music|band", "🎵"),
    ("games?|gaming", "🎮"), ("book|reading|library", "📚"), ("class|lecture|course|lesson", "🎓"),
    ("exam|test|quiz", "📝"), ("interview", "💼"), ("standup|stand-up|sync|meeting|1:1|1-1", "💬"),
    ("call|phone|ring", "📞"), ("zoom|video|webinar", "🎥"), ("demo|launch|release|ship", "🚀"),
    ("deadline|due|submit", "⏰"), ("rent|pay|bills?|tax(?:es)?|invoice", "💸"),
    ("shop|shopping|groceries|market", "🛒"), ("clean|laundry|chores", "🧹"), ("wedding", "💒"),
    ("date|anniversary", "💜"), ("delivery|parcel|package", "📦"), ("move|moving", "🚚"),
)


def icon(title: str) -> str:
    """A picture that suits the title, if one does."""
    for words, picture in ICONS:
        if re.search(rf"\b(?:{words})\b", title, re.IGNORECASE):
            return picture
    return ""


def titled(title: str) -> str:
    return f"{icon(title)} {title}".strip()


def short_day(value: date, today: date) -> str:
    year = f" {value.year}" if value.year != today.year else ""
    return f"{value:%a} {value.day} {value:%b}{year}"


def long_day(value: date, today: date) -> str:
    year = f" {value.year}" if value.year != today.year else ""
    return f"{value:%A} {value.day} {value:%B}{year}"


def when(start: date, end: date, today: date) -> str:
    """Such as "Fri 2 Jan, 13:00–14:30"."""
    if all_day(start):
        last = end - DAY
        first = short_day(start, today)
        return first if last <= start else f"{first} – {short_day(last, today)}"
    start, end = localize(start), localize(end)
    text = f"{short_day(start.date(), today)}, {start:%H:%M}"
    if end == start:
        return text
    if start.date() == end.date():
        return f"{text}–{end:%H:%M}"
    return f"{text} – {short_day(end.date(), today)}, {end:%H:%M}"


def clock(item: Occurrence, day: date) -> str:
    """The time to show next to an event on one of its days."""
    if item.all_day:
        return "all day"
    if item.start.date() == day:
        return f"{item.start:%H:%M}"
    return f"→{item.end:%H:%M}" if item.end.date() == day else "all day"


def span(minutes: int) -> str:
    """Such as "1h 30m"."""
    hours, minutes = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours}h" if hours else "", f"{minutes}m" if minutes else "") if p) or "0m"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def day_distance(value: date, today: date) -> str:
    days = (value - today).days
    near = {0: "today", 1: "tomorrow", -1: "yesterday"}
    if days in near:
        return near[days]
    size = abs(days)
    text = (
        _plural(size, "day") if size < 14 else _plural(round(size / 7), "week") if size < 60
        else _plural(round(size / 30.4), "month") if size < 700 else _plural(round(size / 365.25), "year")
    )
    return f"in {text}" if days > 0 else f"{text} ago"


def distance(start: date, now: datetime) -> str:
    """How far away something is, such as "in 25 min" or "in 3 days"."""
    if all_day(start):
        return day_distance(start, now.date())
    seconds = (instant(start) - instant(now)).total_seconds()
    minutes = -int(-seconds // 60) if seconds > 0 else 0
    if seconds <= 0:
        return "now" if seconds > -60 else day_distance(localize(start).date(), now.date())
    if minutes < 60:
        return f"in {minutes} min"
    if minutes < 12 * 60:
        return f"in {span(minutes - minutes % 5)}"
    return day_distance(localize(start).date(), now.date())


def rule_parts(rule: str) -> dict[str, str]:
    return dict(p.split("=", 1) for p in rule.upper().split(";") if "=" in p)


def repeats(rule: str, today: date) -> str:
    """Such as "every Monday and Friday until 3 Mar"."""
    if not rule:
        return ""
    parts = rule_parts(rule)
    freq, days = parts.get("FREQ", ""), [d for d in parts.get("BYDAY", "").split(",") if d]
    every = int(parts["INTERVAL"]) if parts.get("INTERVAL", "").isdigit() else 1
    unit = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}.get(freq)
    if unit is None or set(parts) - {"FREQ", "BYDAY", "INTERVAL", "UNTIL", "COUNT", "WKST", "BYMONTHDAY", "BYMONTH"}:
        return "repeats in a custom pattern"
    text = f"every {unit}" if every == 1 else f"every {every} {unit}s"
    names = [DAYS[CODES.index(d)] for d in days if d in CODES]
    ranked = re.fullmatch(r"([+-]?\d)([A-Z]{2})", days[0]) if len(days) == 1 else None
    if freq == "WEEKLY" and names and len(names) == len(days):
        if set(days) == set(CODES[:5]):
            names = ["weekday"]
        joined = " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
        text = f"every {joined}" if every == 1 else f"{text} on {joined}"
    elif freq == "MONTHLY" and ranked and ranked[2] in CODES:
        rank = {"1": "first", "2": "second", "3": "third", "4": "fourth", "5": "fifth", "-1": "last"}
        text += f" on the {rank.get(ranked[1].lstrip('+'), ranked[1])} {DAYS[CODES.index(ranked[2])]}"
    elif freq == "MONTHLY" and parts.get("BYMONTHDAY") == "-1":
        text += " on the last day"
    elif freq == "MONTHLY" and "BYMONTHDAY" in parts:
        text += f" on day {parts['BYMONTHDAY'].replace(',', ', ')}"
    elif days and freq != "WEEKLY" and not (freq == "DAILY" and names):
        return "repeats in a custom pattern"
    if "COUNT" in parts:
        text += f", {parts['COUNT']} times"
    if match := re.match(r"(\d{4})(\d\d)(\d\d)(?:T(\d\d)(\d\d)(\d\d)(Z?))?", parts.get("UNTIL", "")):
        numbers = [int(n) for n in match.groups()[:6] if n]
        try:
            last = datetime(*numbers, tzinfo=UTC if match[7] else None)
        except ValueError:
            return text
        text += f" until {short_day(localize(last).date() if match[4] else last.date(), today)}"
    return text


def until_text(last: date, start: date) -> str:
    """The end of a rule, inclusive, in the form that suits the start."""
    if all_day(start):
        return f"UNTIL={last:%Y%m%d}"
    close = datetime.combine(last, time(23, 59, 59), start.tzinfo).astimezone(UTC)
    return f"UNTIL={close:%Y%m%dT%H%M%SZ}"


def fit(rule: str, start: date) -> tuple[str, timedelta]:
    """Adjust a rule and start day that were chosen separately so they agree.

    Returns the rule, and how far the start has to move to its first match.
    """
    if not rule:
        return rule, timedelta()
    if match := re.search(r"UNTIL=(\d{4})(\d\d)(\d\d)(T\w+)?", rule):
        if bool(match[4]) == all_day(start):
            last = date(int(match[1]), int(match[2]), int(match[3]))
            rule = rule.replace(match[0], until_text(last, start))
    parts = rule_parts(rule)
    if parts.get("FREQ") == "WEEKLY" and parts.get("BYDAY") in CODES:
        return re.sub(r"BYDAY=\w\w", f"BYDAY={CODES[start.weekday()]}", rule), timedelta()
    naive = datetime.combine(start, time()) if all_day(start) else start.replace(tzinfo=None)
    found = rrulestr(re.sub(r";(?:UNTIL|COUNT|INTERVAL)=\w+", "", rule), dtstart=naive).after(naive, inc=True)
    return rule, (found - naive) if found else timedelta()
