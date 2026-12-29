"""The numbers behind a sprint: what was decided, how fast, and the daily streak."""

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from gmail_tui.jsonfile import read_json, write_json

FILE = "sprints.json"
CLEARING = ("archive", "trash", "snooze")  # decisions that take a card out of the inbox


@dataclass
class Tally:
    counts: dict[str, int] = field(default_factory=dict)
    seconds: float = 0

    @property
    def decided(self) -> int:
        return sum(self.counts.values())

    @property
    def cleared(self) -> int:
        return sum(self.counts.get(kind, 0) for kind in CLEARING)

    @property
    def pace(self) -> float:
        return self.seconds / self.decided if self.decided else 0


def load_days() -> dict[str, int]:
    """How many conversations were decided on each day."""
    data = read_json(FILE)
    if not isinstance(data, dict):
        return {}
    return {day: n for day, n in data.items() if isinstance(n, int) and n > 0}


def record(decided: int, today: date) -> None:
    if decided:
        days = load_days()
        days[today.isoformat()] = days.get(today.isoformat(), 0) + decided
        write_json(FILE, days)


def streak(days: dict[str, int], today: date) -> int:
    """Days in a row with a sprint. Today still counts as open until it ends."""
    day = today if today.isoformat() in days else today - timedelta(days=1)
    count = 0
    while day.isoformat() in days:
        count += 1
        day -= timedelta(days=1)
    return count


def sparkline(values: list[int]) -> str:
    top = max(values, default=0)
    return "".join("▁▂▃▄▅▆▇█"[round(v / top * 7)] if v else "·" for v in values)


def duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02}s" if minutes else f"{rest}s"


def without_quote(body: str) -> tuple[str, bool]:
    """A reply without the earlier message quoted under it."""
    lines = body.rstrip().split("\n")
    end = len(lines)
    while end and (lines[end - 1].startswith(">") or not lines[end - 1].strip()):
        end -= 1
    if end == len(lines):
        return body, False
    # The "On … wrote:" line may be wrapped.
    for size in (1, 2, 3):
        intro = " ".join(lines[max(0, end - size):end])
        if re.fullmatch(r"\s*(On|Le|Am|El|Il) .{5,300}:\s*", intro):
            end = max(0, end - size)
            break
    text = "\n".join(lines[:end]).rstrip()
    return (text, True) if text else (body, False)
