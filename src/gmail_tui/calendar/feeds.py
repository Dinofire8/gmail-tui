"""Read-only calendars from an iCal address.

The address lets anyone read the calendar, so it's treated like a password: it
lives in the keyring and never appears in files, messages or errors.
"""

import json
import os
import ssl
import time
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from icalendar import Calendar

from gmail_tui import auth, config

MAX_BYTES = 10 * 1024 * 1024
TIMEOUT = 20  # for each step
DEADLINE = 60  # for the whole download


class FeedError(Exception):
    """A subscription failed. The message is shown as is and never has the address."""


@dataclass(frozen=True)
class Feed:
    id: str
    name: str


def _folder() -> Path:
    return config.CONFIG_DIR / "calendars"


def _list() -> Path:
    return config.CONFIG_DIR / "calendars.json"


def cache_path(feed: Feed) -> Path:
    return _folder() / f"{feed.id}.ics"


def _secret_name(feed: Feed) -> str:
    return f"calendar:{feed.id}"


def write_private(path: Path, data: bytes) -> None:
    """Replace a file in one step, readable only by the user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path.resolve())  # follow a symlink into dotfiles
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_feeds() -> list[Feed]:
    try:
        feeds = [Feed(str(item["id"]), str(item["name"])) for item in json.loads(_list().read_text())]
    except (OSError, ValueError, TypeError, KeyError):
        return []
    return [feed for feed in feeds if feed.id.isalnum()]  # it's used as a file name


def _save_feeds(feeds: list[Feed]) -> None:
    write_private(_list(), json.dumps([asdict(f) for f in feeds], indent=2).encode())


def check_address(address: str) -> str:
    """The https form of an address the user pasted."""
    address = address.strip()
    for scheme in ("webcal://", "webcals://"):
        if address.lower().startswith(scheme):
            address = "https://" + address[len(scheme):]
    try:
        parts = urlsplit(address)
        valid = parts.scheme == "https" and parts.hostname and parts.port != 0
    except ValueError:
        valid = False
    if not valid or not address.isascii() or any(c.isspace() or not c.isprintable() for c in address):
        raise FeedError("Enter an address that starts with https:// or webcal://")
    if parts.username or parts.password:
        raise FeedError("Addresses with a user name in them aren't supported.")
    return parts._replace(fragment="").geturl()


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise FeedError("The calendar redirects to an address that isn't secure.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(address: str):
    opener = urllib.request.build_opener(
        _HttpsOnly, urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
    request = urllib.request.Request(
        address, headers={"User-Agent": "gmail-tui", "Accept": "text/calendar, */*;q=0.1"}
    )
    return opener.open(request, timeout=TIMEOUT)


def download(address: str) -> bytes:
    """Fetch and check a calendar. Raises FeedError only, without the address."""
    problem = None
    try:
        deadline = time.monotonic() + DEADLINE
        data = b""
        with _open(address) as response:
            while chunk := response.read1(65536):
                data += chunk
                if len(data) > MAX_BYTES:
                    raise FeedError("That calendar is over 10 MB, which is too large.")
                if time.monotonic() > deadline:
                    raise FeedError("The calendar took too long to download.")
        if b"BEGIN:VCALENDAR" not in data[:2000].upper():
            raise FeedError("That address didn't return a calendar. Check you copied all of it.")
        Calendar.from_ical(data)
        return data
    except FeedError as error:
        problem = str(error)
    except HTTPError as error:
        problem = (
            "The server says that calendar doesn't exist. Its address may have been reset."
            if error.code in (404, 410) else f"The server answered with error {error.code}."
        )
    except TimeoutError:
        problem = "The calendar took too long to download."
    except URLError as error:
        problem = (
            "The server's security certificate isn't valid."
            if isinstance(error.reason, ssl.SSLError) else "Couldn't reach the calendar's server."
        )
    except ValueError:
        problem = "The calendar couldn't be read."
    except Exception:  # library errors can quote the address, so don't repeat them
        problem = "Couldn't download the calendar."
    # Raised out here so the original error isn't attached to this one.
    raise FeedError(problem)


def subscribe(name: str, address: str) -> tuple[Feed, bool]:
    """Add a calendar. Also returns whether its address went in the keyring."""
    address = check_address(address)
    data = download(address)
    feed = Feed(uuid.uuid4().hex, name.strip() or "Calendar")
    in_keyring = auth.save_secret(_secret_name(feed), address)
    write_private(cache_path(feed), data)
    _save_feeds([*load_feeds(), feed])
    return feed, in_keyring


def refresh(feed: Feed) -> None:
    """Update the saved copy. It's left alone if this fails."""
    address = auth.load_secret(_secret_name(feed))
    if not address:
        raise FeedError("Its address is missing. Remove the calendar and add it again.")
    data = download(address)
    if feed in load_feeds():  # it may have been removed meanwhile
        write_private(cache_path(feed), data)


def unsubscribe(feed: Feed) -> None:
    auth.delete_secret(_secret_name(feed))
    _save_feeds([f for f in load_feeds() if f.id != feed.id])
    cache_path(feed).unlink(missing_ok=True)
