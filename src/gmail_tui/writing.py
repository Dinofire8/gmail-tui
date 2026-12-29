"""Looking over a message while it's written, and before it's sent."""

import re

from gmail_tui.compose import FORWARDED, Draft
from gmail_tui.models import split_addresses

MANY = 5
BLANK = re.compile(r"\{[A-Za-z][\w ]{0,30}\}")
MENTIONS_FILE = re.compile(
    r"\b(attached|attaching|attachments?|enclosed|enclosing)\b", re.IGNORECASE
)


def own_text(body: str) -> str:
    """What the user wrote: no quotes, signature or forwarded message."""
    lines, in_signature = [], False
    every = body.split("\n")
    for line, following in zip(every, [*every[1:], ""]):
        if line == FORWARDED:
            break
        if line.startswith(">") or (line.endswith(" wrote:") and following.startswith(">")):
            in_signature = False
            continue
        if line == "-- ":
            in_signature = True
        if not in_signature:
            lines.append(line)
    return "\n".join(lines).strip()


def blanks(text: str) -> list[tuple[int, int]]:
    """Where unfilled {placeholders} are, leaving out quoted lines."""
    found = []
    for match in BLANK.finditer(text):
        start = text.rfind("\n", 0, match.start()) + 1
        if not text.startswith(">", start):
            found.append(match.span())
    return found


def count(body: str) -> str:
    words = len(own_text(body).split())
    if not words:
        return "0 words"
    minutes = round(words / 220)
    reading = f"{minutes} min read" if minutes else "under a minute to read"
    return f"{words:,} word{'' if words == 1 else 's'} · {reading}"


def _names(items: list[str], shown: int = 3) -> str:
    left = len(items) - shown
    text = ", ".join(items[:shown])
    return f"{text} and {left} more" if left > 0 else text


def problems(draft: Draft) -> list[str]:
    """Likely mistakes, as sentences to show before sending."""
    found = []
    text = own_text(draft.body)
    replying = draft.subject.lower().startswith(("re:", "fwd:"))
    searched = text if replying else f"{draft.subject}\n{text}"
    if not draft.attachments and (match := MENTIONS_FILE.search(searched)):
        found.append(f"You wrote “{match[0]}”, but no file is attached.")
    if not draft.subject.strip():
        found.append("The subject is empty.")
    if not text and not draft.attachments and FORWARDED not in draft.body:
        found.append("You haven't written anything.")
    left = list(dict.fromkeys(BLANK.findall(f"{draft.subject}\n{text}")))
    if left:
        found.append(f"Still to fill in: {_names(left)}.")
    people = list(dict.fromkeys(a.lower() for _, a in split_addresses(draft.to, draft.cc)))
    if len(people) >= MANY:
        kind = "This reply" if draft.in_reply_to else "This"
        found.append(f"{kind} goes to {len(people)} people: {_names(people)}.")
    return found
