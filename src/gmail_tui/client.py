"""IMAP and SMTP access. One client serves one account, for every provider."""

import base64
import imaplib
import re
import smtplib
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage

from gmail_tui import auth
from gmail_tui.accounts import Account
from gmail_tui.auth import AuthError
from gmail_tui.models import Email, Summary, parse_sender

TIMEOUT = 30
MAX_THREAD_MESSAGES = 20
HEADERS = (
    "FROM TO SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO"
    " LIST-UNSUBSCRIBE LIST-ID PRECEDENCE AUTO-SUBMITTED"
)
CONNECTION_ERRORS = (imaplib.IMAP4.abort, OSError)

ROLES = {
    "\\sent": "sent", "\\trash": "trash", "\\junk": "spam", "\\drafts": "drafts",
    "\\all": "all", "\\archive": "archive", "\\flagged": "starred", "\\important": "important",
}
# For servers that don't mark their special folders.
ROLE_NAMES = {
    "sent": "sent", "trash": "trash", "bulk": "spam", "bulk mail": "spam", "spam": "spam",
    "junk": "spam", "draft": "drafts", "drafts": "drafts", "archive": "archive",
}


class MailError(Exception):
    """A mail operation failed. The message is shown as is."""


class MaybeSent(MailError):
    """The connection broke before the server confirmed a message."""


@dataclass(frozen=True)
class Folder:
    name: str  # as the server spells it
    label: str
    role: str = ""


def quote(text: str) -> str:
    text = text.replace("\r", " ").replace("\n", " ")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def decode_folder(name: str) -> str:
    """Decode IMAP's modified UTF-7."""

    def decode(match: re.Match) -> str:
        if not match[1]:
            return "&"
        data = match[1].replace(",", "/")
        return base64.b64decode(data + "=" * (-len(data) % 4)).decode("utf-16-be")

    try:
        return re.sub(r"&([^-]*)-", decode, name)
    except ValueError:
        return name


def parse_folder(line: bytes | tuple) -> Folder | None:
    if isinstance(line, tuple):  # name sent as a literal
        head, name = line[0].decode(), line[1].decode("utf-8", "replace")
        match = re.match(r'\((.*?)\) (?:"(.*?)"|NIL)', head)
    else:
        text = line.decode("utf-8", "replace")
        match = re.match(r'\((.*?)\) (?:"(.*?)"|NIL) (.+)$', text)
        if match:
            name = match[3]
            if name.startswith('"'):
                name = re.sub(r"\\(.)", r"\1", name[1:-1])
    if not match:
        return None
    flags = {f.lower() for f in match[1].split()}
    if "\\noselect" in flags or "\\nonexistent" in flags:
        return None
    label = decode_folder(name).removeprefix("[Gmail]/").removeprefix("[Google Mail]/")
    if name.upper() == "INBOX":
        return Folder(name, "Inbox", "inbox")
    role = next((ROLES[f] for f in flags if f in ROLES), "")
    return Folder(name, label, role or ROLE_NAMES.get(label.lower(), ""))


def parse_fetch(data: list) -> list[tuple[bytes, bytes]]:
    """Group imaplib's FETCH output into (attributes, literal) pairs."""
    rows: list[list[bytes]] = []
    for item in data:
        if isinstance(item, tuple):
            rows.append([item[0], item[1]])
        elif isinstance(item, bytes) and rows:
            rows[-1][0] += b" " + item  # attributes may follow the literal
    return [(meta, literal) for meta, literal in rows]


def _uid(meta: bytes) -> int:
    match = re.search(rb"\bUID (\d+)", meta)
    return int(match[1]) if match else 0


def uid_set(uids: list[int]) -> str:
    return ",".join(map(str, uids))


class MailClient:
    def __init__(self, account: Account, secret: str | None = None):
        self.account = account
        self._secret = secret
        self._conn: imaplib.IMAP4 | None = None
        self._lock = threading.RLock()  # imaplib connections aren't thread-safe
        self._selected: str | None = None
        self._validity: dict[str, bytes] = {}
        self._folders: list[Folder] = []
        self._gmail = False

    # --- connection ---

    def _open_imap(self) -> imaplib.IMAP4:
        provider = self.account.provider
        return imaplib.IMAP4_SSL(
            provider.imap_host, provider.imap_port,
            ssl_context=ssl.create_default_context(), timeout=TIMEOUT,
        )

    def _open_smtp(self) -> smtplib.SMTP:
        provider = self.account.provider
        return smtplib.SMTP_SSL(
            provider.smtp_host, provider.smtp_port, local_hostname="localhost",
            context=ssl.create_default_context(), timeout=TIMEOUT,
        )

    def _get_secret(self) -> str:
        if self._secret is None:
            self._secret = auth.load_secret(self.account.email)
        if not self._secret:
            raise AuthError(f"No saved login for {self.account.email}. Add the account again.")
        return self._secret

    def _xoauth2(self) -> str:
        token = auth.google_access_token(self.account.email, self._get_secret())
        return f"user={self.account.email}\1auth=Bearer {token}\1\1"

    def _login_failed(self, detail: object) -> AuthError:
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        name = self.account.provider.name
        hint = (
            f"{name} rejected the login. Use an app password, not your normal password."
            if self.account.auth == "password"
            else f"{name} rejected the sign-in. Check you picked {self.account.email}."
        )
        return AuthError(f"{hint}\n({detail})")

    def _connect(self) -> imaplib.IMAP4:
        if self._conn is not None:
            return self._conn
        xoauth2 = self._xoauth2() if self.account.auth == "oauth" else None
        secret = self._get_secret()
        conn = self._open_imap()
        try:
            if xoauth2:
                # A non-empty challenge carries an error; answer it with nothing.
                conn.authenticate("XOAUTH2", lambda c: b"" if c else xoauth2.encode())
            else:
                conn.login(self.account.email, secret)
        except imaplib.IMAP4.abort:
            conn.shutdown()
            raise
        except imaplib.IMAP4.error as error:
            conn.shutdown()
            detail = error.args[0] if error.args else error
            raise self._login_failed(detail) from error
        except UnicodeEncodeError as error:
            conn.shutdown()
            raise AuthError("The email or app password has unsupported characters.") from error
        # Capabilities often change after login.
        _, caps = conn.capability()
        conn.capabilities = tuple((caps[-1] or b"").decode().upper().split())
        self._gmail = "X-GM-EXT-1" in conn.capabilities
        self._conn, self._selected = conn, None
        return conn

    def _drop(self) -> None:
        conn, self._conn, self._selected = self._conn, None, None
        if conn is not None:
            try:
                conn.shutdown()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            self._drop()

    def _run[T](self, action: Callable[[imaplib.IMAP4], T]) -> T:
        """Run an action, reconnecting once if an idle connection had died."""
        with self._lock:
            reused = self._conn is not None
            try:
                try:
                    return action(self._connect())
                except CONNECTION_ERRORS:
                    self._drop()
                    if not reused:
                        raise
                    return action(self._connect())
            except CONNECTION_ERRORS as error:
                self._drop()
                raise MailError(
                    f"Can't reach {self.account.provider.name}: {error}"
                ) from error
            except imaplib.IMAP4.error as error:
                raise MailError(str(error)) from error

    @staticmethod
    def _ok(response: tuple) -> list:
        status, data = response
        if status != "OK":
            detail = data[0] if data else b""
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", "replace")
            raise MailError(f"The server refused: {detail or status}")
        return data

    def _select(self, conn: imaplib.IMAP4, folder: str, fresh: bool = False) -> int:
        """Open a folder and return its message count (0 if it was already open)."""
        if self._selected == folder and not fresh:
            return 0
        self._selected = None
        data = self._ok(conn.select(quote(folder)))
        _, validity = conn.response("UIDVALIDITY")
        known = self._validity.get(folder)
        if fresh or known is None:
            self._validity[folder] = validity[0] or b""
        elif known != (validity[0] or b""):
            # Old UIDs may now point at different messages.
            raise MailError("This folder changed on the server. Refresh and try again.")
        self._selected = folder
        return int(data[0] or 0)

    # --- reading ---

    def check(self) -> None:
        """Log in, raising if that fails."""
        self._run(lambda conn: conn.noop())

    def folders(self) -> list[Folder]:
        def action(conn):
            found = [parse_folder(line) for line in self._ok(conn.list()) if line]
            return [f for f in found if f]

        if not self._folders:
            order = ["inbox", "starred", "important", "sent", "drafts", "archive", "all", "spam", "trash", ""]
            self._folders = sorted(
                self._run(action), key=lambda f: (order.index(f.role), f.label.lower())
            )
        return self._folders

    def folder(self, role: str) -> Folder | None:
        return next((f for f in self.folders() if f.role == role), None)

    def list_messages(
        self, folder: str, limit: int, offset: int = 0, query: str | list[tuple[str, str]] = ""
    ) -> tuple[list[Summary], bool]:
        """Messages newest first, skipping `offset`, and whether older ones exist."""

        def action(conn):
            count = self._select(conn, folder, fresh=True)
            if query:
                uids = self._search(conn, query)
                end = len(uids) - offset
                chosen = uids[max(0, end - limit):max(0, end)]
                more = end > limit
                fetch, target = (lambda *a: conn.uid("FETCH", *a)), uid_set(chosen)
            else:
                end = count - offset
                more = end > limit
                target = f"{max(1, end - limit + 1)}:{end}" if end > 0 else ""
                fetch = conn.fetch
            if not target:
                return [], False
            return self._summaries(fetch, target), more

        return self._run(action)

    def _summaries(self, fetch: Callable, target: str) -> list[Summary]:
        extra = " X-GM-THRID" if self._gmail else ""
        data = self._ok(fetch(
            target, f"(UID FLAGS INTERNALDATE{extra} BODY.PEEK[HEADER.FIELDS ({HEADERS})])",
        ))
        return [self._summary(*row) for row in parse_fetch(data)]

    def find_thread(self, folder: str, thread_key: str) -> list[Summary]:
        """The messages of a conversation in a folder, found by its key alone."""
        by_id = thread_key.startswith("<") and thread_key.isascii()
        if not (by_id or thread_key.isdigit()):
            return []

        def action(conn):
            self._select(conn, folder)
            conn.noop()  # hear about new mail without losing track of the folder's UIDs
            if self._gmail and not by_id:
                criteria = ["X-GM-THRID", thread_key]
            else:
                criteria = ["OR", "OR"]
                for header in ("Message-ID", "References", "In-Reply-To"):
                    criteria += ["HEADER", header, quote(thread_key)]
            data = self._ok(conn.uid("SEARCH", *criteria))
            uids = [int(uid) for uid in (data[0] or b"").split()]
            if not uids:
                return []
            found = self._summaries(lambda *a: conn.uid("FETCH", *a), uid_set(uids))
            return [m for m in found if m.thread_key == thread_key]

        return self._run(action)

    @staticmethod
    def _summary(meta: bytes, headers: bytes) -> Summary:
        flags = re.search(rb"FLAGS \((.*?)\)", meta)
        thread = re.search(rb"X-GM-THRID (\d+)", meta)
        when = imaplib.Internaldate2tuple(meta)
        return Summary.from_headers(
            _uid(meta), headers,
            {f.lower() for f in flags[1].decode().split()} if flags else set(),
            datetime.fromtimestamp(time.mktime(when)) if when else datetime.fromtimestamp(0),
            thread[1].decode() if thread else None,
        )

    def _search(self, conn: imaplib.IMAP4, query: str | list[tuple[str, str]]) -> list[int]:
        if isinstance(query, list):
            return self._search_keys(conn, query)
        key = "X-GM-RAW" if self._gmail else "TEXT"
        if query.isascii():
            response = conn.uid("SEARCH", key, quote(query))
        else:
            conn.literal = query.encode()
            response = conn.uid("SEARCH", "CHARSET", "UTF-8", key)
        data = self._ok(response)
        return sorted(int(uid) for uid in (data[0] or b"").split())

    def _search_keys(self, conn: imaplib.IMAP4, keys: list[tuple[str, str]]) -> list[int]:
        """Search by standard keys, such as [("FROM", "sam"), ("UNSEEN", "")]."""
        args: list[str | bytes] = []
        literal = None
        for key, text in sorted(keys, key=lambda k: not k[1].isascii()):
            args.append(key)
            if text.isascii():
                if text:
                    args.append(text if key in ("SINCE", "BEFORE") else quote(text))
            elif literal is None:  # imaplib can send one literal, at the end
                literal = text.encode()
                args.pop()
                last = key
            else:
                args.append(quote(text).encode())
        if literal is not None:
            args = ["CHARSET", "UTF-8", *args, last]
            conn.literal = literal
        data = self._ok(conn.uid("SEARCH", *args))
        return sorted(int(uid) for uid in (data[0] or b"").split())

    def _expand(self, conn: imaplib.IMAP4, uids: list[int], thread_key: str) -> list[int]:
        """Add messages of the conversation that aren't loaded in the list yet."""
        if not (self._gmail and thread_key.isdigit()):
            return sorted(uids, reverse=True)
        data = self._ok(conn.uid("SEARCH", "X-GM-THRID", thread_key))
        return sorted({*uids, *map(int, (data[0] or b"").split())}, reverse=True)

    def read_thread(self, folder: str, uids: list[int], thread_key: str) -> tuple[list[Email], int]:
        """The newest messages of a conversation, and how many older ones were left out."""

        def action(conn):
            self._select(conn, folder)
            every = self._expand(conn, uids, thread_key)
            chosen = every[:MAX_THREAD_MESSAGES]
            data = self._ok(conn.uid("FETCH", uid_set(chosen), "(UID BODY.PEEK[])"))
            emails = [Email.from_bytes(raw, _uid(meta)) for meta, raw in parse_fetch(data)]
            if not emails:
                raise MailError("This message is no longer in the folder.")
            return sorted(emails, key=lambda e: e.uid, reverse=True), len(every) - len(chosen)

        return self._run(action)

    def header(self, folder: str, uid: int, name: str) -> str:
        """One header of one message, or an empty string."""

        def action(conn):
            self._select(conn, folder)
            data = self._ok(conn.uid(
                "FETCH", str(uid), f"(UID BODY.PEEK[HEADER.FIELDS ({name})])"
            ))
            return next((raw for _, raw in parse_fetch(data)), b"")

        return " ".join(self._run(action).decode("utf-8", "replace").partition(":")[2].split())

    def find_from(self, folder: str, address: str) -> tuple[list[int], int, bytes]:
        """Everything one sender has in a folder, for move_batch.

        Returns the UIDs, how many starred messages were left out, and the
        folder's validity, which says whether those UIDs still mean the same mail.
        """
        if not address.isascii():
            raise MailError("Can't search for an address with these characters.")

        def action(conn):
            self._select(conn, folder, fresh=True)
            data = self._ok(conn.uid("SEARCH", "FROM", quote(address)))
            uids = sorted(map(int, (data[0] or b"").split()))
            found, starred = [], 0
            for start in range(0, len(uids), 500):
                rows = self._ok(conn.uid(
                    "FETCH", uid_set(uids[start:start + 500]),
                    "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM)])",
                ))
                for row in parse_fetch(rows):
                    message = self._summary(*row)
                    # The server also matches names and longer addresses.
                    if parse_sender(message.sender)[1].lower() != address.lower():
                        continue
                    if message.starred:
                        starred += 1
                    else:
                        found.append(message.uid)
            return found, starred, self._validity[folder]

        return self._run(action)

    def unread_count(self, folder: str) -> int:
        """Unread messages in a folder, whether or not they're in the list."""

        def action(conn):
            self._select(conn, folder)
            conn.noop()  # hear about new mail
            data = self._ok(conn.uid("SEARCH", "UNSEEN"))
            return len((data[0] or b"").split())

        return self._run(action)

    def thread_size(self, folder: str, uids: list[int], thread_key: str) -> int:
        """How many bytes read_thread would download."""

        def action(conn):
            self._select(conn, folder)
            chosen = self._expand(conn, uids, thread_key)[:MAX_THREAD_MESSAGES]
            data = self._ok(conn.uid("FETCH", uid_set(chosen), "(UID RFC822.SIZE)"))
            return sum(int(size) for size in re.findall(rb"RFC822\.SIZE (\d+)", b" ".join(filter(None, data))))

        return self._run(action)

    def validity(self, folder: str) -> str:
        """What the folder's UIDs depend on, or "" if it hasn't been opened."""
        return self._validity.get(folder, b"").decode("ascii", "replace")

    def expect_validity(self, folder: str, validity: str) -> None:
        """Refuse saved UIDs if the folder was rebuilt since they were saved."""
        if validity:
            self._validity.setdefault(folder, validity.encode())

    # --- changing ---

    def set_flag(self, folder: str, uids: list[int], thread_key: str, flag: str, on: bool) -> None:
        def action(conn):
            self._select(conn, folder)
            targets = self._expand(conn, uids, thread_key)
            self._ok(conn.uid("STORE", uid_set(targets), "+FLAGS" if on else "-FLAGS", f"({flag})"))

        self._run(action)

    def move(self, folder: str, uids: list[int], thread_key: str, role: str) -> None:
        """Move a conversation to the archive or trash."""
        target = self.folder(role) or (self.folder("all") if role == "archive" else None)
        if target is None:
            raise MailError(f"{self.account.provider.name} has no {role} folder.")

        def action(conn):
            self._select(conn, folder)
            chosen = uid_set(self._expand(conn, uids, thread_key))
            if "MOVE" in conn.capabilities:
                self._ok(conn.uid("MOVE", chosen, quote(target.name)))
                return
            self._ok(conn.uid("COPY", chosen, quote(target.name)))
            self._ok(conn.uid("STORE", chosen, "+FLAGS", "(\\Deleted)"))
            # A plain EXPUNGE would also erase mail another client had marked.
            if "UIDPLUS" in conn.capabilities:
                self._ok(conn.uid("EXPUNGE", chosen))

        self._run(action)

    def move_batch(self, folder: str, uids: list[int], validity: bytes, role: str) -> None:
        """Move exactly these messages, unless the folder was rebuilt since find_from."""
        with self._lock:
            self._run(lambda conn: self._select(conn, folder, fresh=True))
            if self._validity[folder] != validity:
                raise MailError("This folder changed on the server. Nothing more was moved.")
            self.move(folder, uids, "", role)

    def _login_smtp(self, smtp: smtplib.SMTP) -> None:
        if self.account.auth == "oauth":
            xoauth2 = self._xoauth2()
            smtp.ehlo()
            smtp.auth("XOAUTH2", lambda challenge=None: "" if challenge else xoauth2)
        else:
            smtp.login(self.account.email, self._get_secret())

    def send(self, message: EmailMessage) -> str | None:
        """Send a message. Returns a warning if it was only partly delivered."""
        name = self.account.provider.name
        started = sent = False
        try:
            with self._open_smtp() as smtp:
                self._login_smtp(smtp)
                started = True
                refused = smtp.send_message(message)
                sent = True
        except smtplib.SMTPAuthenticationError as error:
            raise self._login_failed(error.smtp_error) from error
        except smtplib.SMTPRecipientsRefused as error:
            raise MailError(f"Refused by {name}: {', '.join(error.recipients)}") from error
        except (smtplib.SMTPException, OSError, UnicodeError) as error:
            refusal = isinstance(
                error, (smtplib.SMTPResponseException, smtplib.SMTPNotSupportedError, UnicodeError)
            )
            if started and not sent and not refusal:
                raise MaybeSent(f"The connection to {name} broke while sending: {error}") from error
            if not sent:  # otherwise only the goodbye failed
                raise MailError(f"Not sent: {error}") from error
        return f"Sent, but {name} refused: {', '.join(refused)}" if refused else None

    def was_sent(self, message_id: str) -> bool:
        """Whether a message is in the Sent folder."""
        sent = self.folder("sent")
        if sent is None:
            raise MailError(f"{self.account.provider.name} has no sent folder.")

        def action(conn):
            self._select(conn, sent.name, fresh=True)
            found = self._ok(conn.uid("SEARCH", "HEADER", "Message-ID", quote(message_id)))
            return bool((found[0] or b"").strip())

        return self._run(action)

    def save_sent(self, message: EmailMessage) -> None:
        """Keep a copy in Sent, unless the provider has already saved one."""
        sent = self.folder("sent")
        if sent is None or self._gmail:  # Gmail always saves its own
            return
        time.sleep(3)

        def action(conn):
            self._select(conn, sent.name, fresh=True)
            found = self._ok(conn.uid("SEARCH", "HEADER", "Message-ID", quote(message["Message-ID"])))
            if not (found[0] or b"").strip():
                self._ok(conn.append(quote(sent.name), "(\\Seen)", None, message.as_bytes()))

        self._run(action)
