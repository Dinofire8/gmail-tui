"""Changing the signature in a message that's being written."""

import re

from gmail_tui.compose import FORWARDED

# Where the text of an earlier message starts, as compose.reply and compose.forward add it.
QUOTED = re.compile(rf"\n\n(?:{re.escape(FORWARDED)}\n|[^\n]* wrote:\n(?:>|\n|\Z))")


def block(signature: str) -> str:
    return f"\n\n-- \n{signature.strip()}\n" if signature.strip() else ""


def swap(body: str, old: str, new: str) -> tuple[int, int, str] | None:
    """What to replace so the text has another signature: start, end and new text.

    None if there's nothing to change, or if the old signature was edited or removed.
    """
    before, after = block(old), block(new)
    if before == after:
        return None
    quoted = QUOTED.search(body)
    end = quoted.start() if quoted else len(body)
    if not before:
        return end, end, after
    # Never look in the earlier message, which can have the same signature.
    start = body.rfind(before, 0, end)
    if start < 0 and body.endswith(before.rstrip("\n")) and not quoted:
        before = before.rstrip("\n")  # only the last line break is gone
        start = len(body) - len(before)
    return (start, start + len(before), after) if start >= 0 else None
