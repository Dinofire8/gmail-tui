"""The one place that decides which characters may reach the terminal."""

import re
import unicodedata

URL = re.compile(r"https?://[^\s<>\"\u201c\u201d]+")
# Invisible, but not in a category that says so. Newsletters pad previews with them.
BLANKS = dict.fromkeys(map(ord, "\u034f\u115f\u1160\u3164\uffa0"))


def clean(text: str, multiline: bool = False) -> str:
    """Drop control and invisible characters so mail can't touch the terminal."""
    if multiline:
        text = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    else:
        text = " ".join(text.split())
    return "".join(
        c for c in text.translate(BLANKS)
        if (c == "\n" and multiline)
        or c == "\u200d"  # joins emoji
        or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co")
    )


def find_urls(text: str) -> list[tuple[int, int, str]]:
    """Bare addresses in text as (start, end, url), without trailing punctuation."""
    found = []
    for match in URL.finditer(text):
        url = match[0].rstrip(".,;:!?)]}'*")
        found.append((match.start(), match.start() + len(url), url))
    return found
