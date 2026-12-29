"""Leaving mailing lists safely. Nothing here runs without the user confirming first."""

import http.client
import ipaddress
import re
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, unquote, urlsplit

from gmail_tui import localdata
from gmail_tui.insights import DAY, Record
from gmail_tui.jsonfile import locked
from gmail_tui.models import clean, parse_sender

TIMEOUT = 15
GRACE = 10 * DAY  # senders get this long to stop
ONE_CLICK = "List-Unsubscribe=One-Click"
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsubscribeError(Exception):
    """The request failed. The message is shown as is."""


@dataclass(frozen=True)
class Method:
    kind: str  # "one-click", "email" or "link"
    target: str  # a URL, or an email address
    host: str  # where the request goes, in ASCII so lookalike letters show
    subject: str = ""
    body: str = ""


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if ip in NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner:
            return _public(str(inner))
    return ip.is_global and not ip.is_multicast


def _web_host(url: str) -> str | None:
    """The host of a link that's safe to offer, else None."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".").encode("idna").decode()
        parts.port  # raises if it isn't a number
    except (ValueError, UnicodeError):
        return None
    if parts.username is not None or parts.scheme not in ("http", "https") or not host:
        return None
    try:
        return host if _public(host) else None
    except ValueError:
        pass  # a name, not an address
    # Browsers also read "127.1" or "0x7f.1" as addresses.
    last = host.rpartition(".")[2]
    if "." not in host or last[0].isdigit() or last in ("localhost", "local", "internal", "lan", "home"):
        return None
    return host


def _mail_method(uri: str) -> Method | None:
    address, _, query = uri[len("mailto:"):].partition("?")
    address = unquote(address).strip()
    if not re.fullmatch(r"[^\s@<>,;:\"()\\]+@[^\s@<>,;:\"()\\]+\.[^\s@<>,;:\"()\\]+", address):
        return None
    try:
        host = address.rpartition("@")[2].encode("idna").decode()
    except UnicodeError:
        return None
    # Only these two fields: a link shouldn't be able to add recipients.
    fields = {k.lower(): v[0] for k, v in parse_qs(query.replace("+", "%2B")).items()}
    return Method(
        "email", address, host,
        clean(fields.get("subject", ""))[:500] or "unsubscribe",
        clean(fields.get("body", ""), multiline=True)[:2000],
    )


def methods(header: str, post_header: str = "") -> list[Method]:
    """The ways a List-Unsubscribe header offers, the best one first."""
    one_click, mails, links = [], [], []
    for uri in re.findall(r"<([^<>]*)>", header):
        uri = "".join(uri.split())  # long links are folded over several lines
        if uri.lower().startswith("mailto:"):
            if method := _mail_method(uri):
                mails.append(method)
        elif host := _web_host(uri):
            secure = uri.lower().startswith("https:")
            if secure and "".join(post_header.split()).lower() == ONE_CLICK.lower():
                one_click.append(Method("one-click", uri, host))
            links.append(Method("link", uri, host))
    links.sort(key=lambda m: not m.target.lower().startswith("https:"))
    return one_click[:1] + mails[:1] + links[:1]


def related(host: str, sender: str) -> bool:
    """Whether the host looks like the sender's own domain."""
    domain = parse_sender(sender)[1].rpartition("@")[2].lower()
    host = host.lower()
    return bool(domain) and (
        host == domain or host.endswith("." + domain) or domain.endswith("." + host)
        or (host.split(".")[-2:] == domain.split(".")[-2:] and len(host.split(".")[-2]) > 3)
    )


class _PinnedConnection(http.client.HTTPSConnection):
    """Connects to an address that was already checked, not to a second lookup."""

    def __init__(self, host: str, port: int, address: str) -> None:
        super().__init__(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        self.address = address

    def connect(self) -> None:
        sock = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _resolve(host: str, port: int) -> str:
    """One of the host's addresses, refusing any that lead into a private network."""
    found = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not found or not all(_public(address) for address in found):
        raise UnsubscribeError(f"{host} points to a private network address, so nothing was sent.")
    # Prefer IPv4, which works even where IPv6 is only half set up.
    return next((a for a in found if ":" not in a), found[0])


def one_click(method: Method) -> None:
    """Send the RFC 8058 request: a fixed form, no cookies, no redirects followed."""
    parts = urlsplit(method.target)
    if parts.scheme != "https" or _web_host(method.target) != method.host:
        raise UnsubscribeError("The unsubscribe link isn't safe to use.")
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    if parts.query:
        path += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=~-._?[]")
    connection = None
    try:
        port = parts.port or 443
        connection = _PinnedConnection(method.host, port, _resolve(method.host, port))
        connection.request("POST", path, body=ONE_CLICK, headers={
            "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "gmail-tui",
        })
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException, UnicodeError) as error:
        raise UnsubscribeError(f"{method.host} didn't answer: {error}") from error
    finally:
        if connection:
            connection.close()
    if 300 <= status < 400:
        raise UnsubscribeError(f"{method.host} tried to redirect the request, which isn't allowed.")
    if not 200 <= status < 300:
        raise UnsubscribeError(f"{method.host} refused the request (error {status}).")


# --- what was unsubscribed ---


def load_history(email: str) -> dict[str, dict]:
    return {
        address: entry for address, entry in localdata.load("unsubscribed", email).items()
        if isinstance(entry, dict) and isinstance(entry.get("at"), int)
    }


@locked()
def remember(email: str, address: str, method: Method) -> None:
    history = load_history(email)
    history[address.lower()] = {"at": int(time.time()), "kind": method.kind, "host": method.host}
    localdata.save("unsubscribed", email, history)


def late_mail(records: list[Record], history: dict[str, dict]) -> dict[str, int]:
    """How much each sender has mailed since they should have stopped."""
    found: dict[str, int] = {}
    for record in records:
        entry = history.get(record.address)
        if entry and not record.sent and record.when > entry["at"] + GRACE:
            found[record.address] = found.get(record.address, 0) + 1
    return found
