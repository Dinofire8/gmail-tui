"""Desktop notifications for new mail, through notify-send."""

import html
import re
import shutil
import subprocess
from datetime import datetime, time

from gmail_tui.models import Summary, clean, display_name

LEVELS = [("Off", "off"), ("Sender only", "sender"), ("Sender and subject", "subject")]
LONGEST = 120
NAMED = 3  # senders mentioned when there are many


def available() -> bool:
    return shutil.which("notify-send") is not None


def parse_quiet(text: str) -> tuple[time, time] | None:
    """Hours such as 22:00-07:00. None if that isn't what it says."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})\s*", text)
    if not match:
        return None
    hours = [int(part) for part in match.groups()]
    try:
        return time(*hours[:2]), time(*hours[2:])
    except ValueError:
        return None


def is_quiet(text: str, now: datetime) -> bool:
    if not (hours := parse_quiet(text)):
        return False
    start, end = hours
    moment = now.time()
    return start <= moment < end if start <= end else moment >= start or moment < end


def _short(text: str) -> str:
    text = clean(text)
    return text if len(text) <= LONGEST else text[:LONGEST - 1] + "…"


def compose(messages: list[Summary], level: str) -> tuple[str, str]:
    """A title of our own words, and a body with what the senders wrote.

    Notification bodies can hold markup, and some desktops also read it in the
    title. So everything from the mail goes in the body, escaped.
    """
    names = list(dict.fromkeys(_short(display_name(m.sender)) or "Someone" for m in messages))
    if len(messages) == 1:
        lines = [names[0]]
        if level == "subject":
            lines.append(_short(messages[0].subject) or "(no subject)")
        return "New mail", html.escape("\n".join(lines), quote=False)
    if level == "subject" and len(messages) <= NAMED:
        lines = [f"{_short(display_name(m.sender))}: {_short(m.subject) or '(no subject)'}" for m in messages]
    else:
        more = len(names) - NAMED
        lines = [", ".join(names[:NAMED]) + (f" and {more} more" if more > 0 else "")]
    return f"{len(messages)} new messages", html.escape("\n".join(lines), quote=False)


def send(title: str, body: str) -> None:
    """Show a notification. Never through a shell, and a title can't pass for an option."""
    _run([
        "notify-send", "--app-name=gmail-tui", "--icon=mail-unread", "--category=email.arrived",
        "--", title, body,
    ])


def _run(command: list[str]) -> None:
    try:
        subprocess.run(
            command, timeout=5, check=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass  # the app shows new mail as well
