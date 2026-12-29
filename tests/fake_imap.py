"""A tiny IMAP server in memory, so the real MailClient can be tested without a network."""

import re
import shlex
from datetime import datetime
from imaplib import Time2Internaldate

from gmail_tui.client import Folder, MailClient

NAMES = {"INBOX": "inbox", "Archive": "archive", "Trash": "trash", "Sent": "sent", "Work": ""}


class Message:
    def __init__(self, uid, headers, date, flags, body="Hello."):
        self.uid, self.headers, self.date, self.flags = uid, headers, date, set(flags)
        self.body = body

    @property
    def raw(self):
        return "".join(f"{k}: {v}\r\n" for k, v in self.headers.items()) + "\r\n"


class Server:
    capabilities = ("IMAP4REV1", "MOVE", "UIDPLUS")

    def __init__(self):
        self.boxes = {name: [] for name in NAMES}
        self.next = {name: 1 for name in NAMES}
        self.validity = {name: "7" for name in NAMES}
        self.log = []
        self.fail = {}  # command: exception to raise once, after doing the work or before
        self.selected, self.codes, self.count = None, {}, 0

    def add(self, sender, subject="hi", folder="INBOX", to="me@example.com", date=None, flags=(), **headers):
        self.count += 1
        fields = {
            "From": sender, "To": to, "Subject": subject, "Message-ID": f"<m{self.count}@example.com>",
        } | {k.replace("_", "-"): v for k, v in headers.items()}
        message = Message(0, {k: v for k, v in fields.items() if v}, date or datetime.now(), flags)
        return self._put(folder, message)

    def _put(self, folder, message):
        copy = Message(self.next[folder], message.headers, message.date, message.flags, message.body)
        self.next[folder] += 1
        self.boxes[folder].append(copy)
        return copy

    def subjects(self, folder):
        return [m.headers.get("Subject") for m in self.boxes[folder]]

    # --- what MailClient calls ---

    def select(self, name):
        self.selected = shlex.split(name)[0]
        self.codes["UIDVALIDITY"] = [self.validity[self.selected].encode()]
        return "OK", [str(len(self.boxes[self.selected])).encode()]

    def noop(self):
        return "OK", [b""]

    def shutdown(self):
        pass

    def response(self, code):
        return code, self.codes.pop(code, [None])

    def _chosen(self, uids):
        box, chosen = self.boxes[self.selected], []
        top = max((m.uid for m in box), default=0)
        for part in uids.split(","):
            low, _, high = part.partition(":")
            ends = [top if e == "*" else int(e) for e in (low, high or low)]
            chosen += [m for m in box if min(ends) <= m.uid <= max(ends)]
        return chosen

    def uid(self, command, *args):
        self.log.append((command, self.selected, *args))
        problem = self.fail.pop(command, None)
        if problem and problem[0] == "before":
            raise problem[1]
        answer = getattr(self, f"_{command.lower()}")(*args)
        if problem:
            raise problem[1]
        return answer

    def _search(self, *args):
        if args[0] == "UID":
            found = self._chosen(args[1])
        else:
            assert args[:2] == ("HEADER", "Message-ID")
            found = [m for m in self.boxes[self.selected] if m.headers.get("Message-ID") == shlex.split(args[2])[0]]
        return "OK", [" ".join(str(m.uid) for m in found).encode()]

    def _fetch(self, uids, what):
        rows = []
        for m in self._chosen(uids):
            head = f"1 (UID {m.uid} FLAGS ({' '.join(sorted(m.flags))}) INTERNALDATE {Time2Internaldate(m.date.astimezone())}"
            if "BODY" not in what:
                rows.append(f"{head})".encode())
            else:
                raw = (m.raw + (m.body if "BODY.PEEK[]" in what else "")).encode()
                rows += [(f"{head} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", rows or [None]

    def _store(self, uids, how, flags):
        for m in self._chosen(uids):
            for flag in re.findall(r"\\\w+", flags):
                (m.flags.add if how[0] == "+" else m.flags.discard)(flag)
        return "OK", [None]

    def _copy(self, uids, name):
        name = shlex.split(name)[0]
        old = self._chosen(uids)
        new = [self._put(name, m).uid for m in old]
        if old and "UIDPLUS" in self.capabilities:
            self.codes["COPYUID"] = [
                f"{self.validity[name]} {','.join(str(m.uid) for m in old)} {','.join(map(str, new))}".encode()
            ]
        return "OK", [None]

    def _move(self, uids, name):
        old = self._chosen(uids)
        self._copy(uids, name)
        self.boxes[self.selected] = [m for m in self.boxes[self.selected] if m not in old]
        return "OK", [None]

    def _expunge(self, uids):
        old = [m for m in self._chosen(uids) if "\\Deleted" in m.flags]
        self.boxes[self.selected] = [m for m in self.boxes[self.selected] if m not in old]
        return "OK", [None]


class ServerClient(MailClient):
    def __init__(self, account, server=None):
        super().__init__(account, "x")
        self.server = server or Server()

    def _connect(self):
        self._conn = self.server
        return self.server

    def folders(self):
        return [Folder(name, name.capitalize() if name == "INBOX" else name, role)
                for name, role in NAMES.items()]

    def list_messages(self, folder, limit, offset=0, query=""):
        def action(conn):
            self._select(conn, folder, fresh=True)
            _, data = conn.uid("FETCH", "1:*", "(BODY)")
            rows = [r for r in data if isinstance(r, tuple)]
            found = sorted((self._summary(*r) for r in rows), key=lambda m: m.date, reverse=True)
            return found[offset:offset + limit], len(found) > offset + limit

        return self._run(action)
