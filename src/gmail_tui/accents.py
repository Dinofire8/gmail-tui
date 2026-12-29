"""How accounts are told apart: a letter and a color for each."""

from dataclasses import dataclass
from zlib import crc32

from textual.color import Color

from gmail_tui.config import valid_color
from gmail_tui.jsonfile import read_json, write_json

FILE = "accents.json"
PALETTE = {
    "Blue": "#5b9cf5",
    "Orange": "#f0913a",
    "Green": "#57b86b",
    "Pink": "#ec6ea6",
    "Teal": "#36b5b0",
    "Yellow": "#e3c13d",
    "Red": "#e8615f",
    "Violet": "#a585f0",
}


@dataclass(frozen=True)
class Badge:
    letter: str
    color: str

    @property
    def style(self) -> str:
        """Dark or light text, whichever can be read on the color."""
        text = "#000000" if Color.parse(self.color).brightness > 0.45 else "#ffffff"
        return f"bold {text} on {self.color}"


def load() -> dict[str, str]:
    """The colors that were chosen, by address."""
    data = read_json(FILE)
    if not isinstance(data, dict):
        return {}
    return {
        email: color for email, color in data.items() if isinstance(color, str) and valid_color(color)
    }


def save(colors: dict[str, str]) -> None:
    write_json(FILE, colors)


def forget(email: str) -> None:
    colors = load()
    if colors.pop(email, None):
        save(colors)


def _letter(email: str, taken: set[str]) -> str:
    local, _, domain = email.partition("@")
    letters = [c for c in local[:1] + domain[:1] + local[1:] + domain[1:] if c.isalnum()]
    for letter in (*letters, *"123456789", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
        # Some letters turn into two when they are made upper case.
        if len(letter.upper()) == 1 and letter.isascii() and letter.upper() not in taken:
            return letter.upper()
    return "?"


def badges(emails: list[str], chosen: dict[str, str]) -> dict[str, Badge]:
    """A letter and color for each account. They don't depend on the order of the accounts."""
    found: dict[str, Badge] = {}
    letters: set[str] = set()
    colors = {chosen[email] for email in emails if email in chosen}
    choices = list(PALETTE.values())
    for email in sorted(emails):
        color = chosen.get(email)
        if color is None:
            start = crc32(email.lower().encode()) % len(choices)
            order = choices[start:] + choices[:start]
            color = next((c for c in order if c not in colors), order[0])
            colors.add(color)
        letter = _letter(email, letters)
        letters.add(letter)
        found[email] = Badge(letter, color)
    return found
