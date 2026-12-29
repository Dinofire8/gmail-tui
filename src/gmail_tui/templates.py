"""Snippets of text with {placeholders}, kept in templates.json."""

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime

from gmail_tui import config
from gmail_tui.accounts import Account
from gmail_tui.drafts import write_private
from gmail_tui.jsonfile import locked
from gmail_tui.models import split_addresses


@dataclass
class Template:
    name: str
    body: str
    subject: str = ""


STARTERS = [
    Template("Quick thanks", "Hi {name},\n\nThank you for {what}. I appreciate it.\n\n{me}"),
    Template(
        "Suggest a meeting",
        "Hi {name},\n\nCould we talk about {topic}? I'm free on {day} at {hour}, "
        "for about 30 minutes.\n\n{me}",
        "Time to talk about {topic}?",
    ),
    Template("Gentle nudge", "Hi {name},\n\nDid you get a chance to look at {what}? No rush.\n\n{me}"),
]


def _path():
    return config.CONFIG_DIR / "templates.json"


def load_templates() -> list[Template]:
    """Raises ValueError if the file is there but can't be used."""
    try:
        data = json.loads(_path().read_text())
        return [Template(**item) for item in data]
    except FileNotFoundError:
        return list(STARTERS)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        raise ValueError(f"Can't read {_path()}: {error}") from error


def save_templates(items: list[Template]) -> None:
    _path().parent.mkdir(parents=True, exist_ok=True)
    write_private(_path(), json.dumps([asdict(t) for t in items], indent=2).encode())


def swap_template(old: Template | None, new: Template | None) -> None:
    """Change, add or remove one. Another copy of the app may have changed the others."""
    with locked():
        items = load_templates()
        index = items.index(old) if old in items else len(items)
        items[index:index + 1] = [new] if new else []
        save_templates(items)


def fill(text: str, account: Account, to: str, now: datetime | None = None) -> str:
    """Fill in what is known. Anything else stays for the user to complete."""
    now = now or datetime.now()
    known = {
        "date": f"{now:%B} {now.day}, {now.year}",
        "time": f"{now:%H:%M}",
        "today": f"{now:%A}",
        "email": account.email,
        "me": account.name,
    }
    people = split_addresses(to)
    if people and people[0][0] and "@" not in people[0][0]:
        known["fullname"] = people[0][0]
        # “Lee, Sam” puts the family name first.
        first = people[0][0].rpartition(",")[2].split() or [people[0][0]]
        known["name"] = first[0]
    return re.sub(r"\{(\w+)\}", lambda m: known.get(m[1].lower()) or m[0], text)
