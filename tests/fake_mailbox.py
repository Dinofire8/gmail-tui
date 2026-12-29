"""A made-up mailbox for the insights tests: a year of mail with known habits."""

import random
import threading
from datetime import datetime, timedelta

from gmail_tui import insights
from gmail_tui.client import Folder, MailError
from gmail_tui.models import Summary
from gmail_tui.tui.app import GmailApp

ME = "me@example.com"
NOW = datetime.now().replace(microsecond=0)
LISTS = [
    ("Daily Deals", "deals@shop.example.com", 1, 0.02),
    ("The Weekly Read", "hello@weekly.example.org", 7, 0.8),
    ("Cloud Status [beta]", "status@cloud.example.net", 3, 0.1),
    ("Fitness Club", "team@fit.example.com", 5, 0.0),
]
FRIENDS = [("Ann Lee", "ann@example.org", 6), ("Bo Berg", "bo@example.net", 11), ("Cy", "cy@example.org", 25)]


class Mailbox:
    """Stands in for MailClient, with folders that really lose moved mail."""

    def __init__(self, account=None, secret=None):
        self.account = account
        self.calls, self.sent = [], []
        self.fail_move = False
        self.one_click = True
        self.gate = threading.Event()  # clear to hold back listing
        self.gate.set()
        self.mail = {"INBOX": [], "Archive": [], "Sent": [], "Trash": []}
        self.uid = 0
        self._fill(random.Random(4))

    def add(self, folder, sender, to, subject, date, thread="", **flags):
        self.uid += 1
        message = Summary(self.uid, sender, to, subject, date, thread or f"t{self.uid}", **flags)
        self.mail[folder].append(message)
        return message

    def _fill(self, rng):
        for name, address, every, read in LISTS:
            day = 1
            while day < 360:
                when = (NOW - timedelta(days=day)).replace(hour=rng.choice([8, 9, 9, 10, 17]))
                self.add(
                    rng.choice(["INBOX", "Archive"]), f"{name} <{address}>", ME,
                    f"{name} no. {400 - day}", when, unread=rng.random() > read, bulk=True,
                    list_unsubscribe=f"<https://{address.partition('@')[2]}/u?id=1>",
                )
                day += rng.randint(1, max(1, 2 * every - 1))
        for name, address, every in FRIENDS:
            day = 100 if name == "Bo Berg" else 3
            while day < 360:
                when = (NOW - timedelta(days=day)).replace(hour=rng.randint(9, 20))
                thread = f"{address}-{day}"
                self.add("INBOX", f"{name} <{address}>", ME, f"Lunch on day {day}?", when, thread)
                if day > 3:
                    self.add("Sent", f"Me <{ME}>", f"{name} <{address}>", f"Re: Lunch on day {day}?",
                             when + timedelta(hours=rng.randint(1, 5)), thread)
                day += every

    def folders(self):
        return [Folder("INBOX", "Inbox", "inbox"), Folder("Sent", "Sent", "sent"),
                Folder("Archive", "Archive", "archive"), Folder("Trash", "Trash", "trash")]

    def folder(self, role):
        return next((f for f in self.folders() if f.role == role), None)

    def list_messages(self, folder, limit, offset=0, query=""):
        self.gate.wait(5)
        ordered = sorted(self.mail[folder], key=lambda m: m.date, reverse=True)
        return ordered[offset:offset + limit], len(ordered) > offset + limit

    def header(self, folder, uid, name):
        self.calls.append(("header", folder, uid, name))
        return "List-Unsubscribe=One-Click" if self.one_click else ""

    def find_from(self, folder, address):
        mine = [m for m in self.mail[folder] if f"<{address}>" in m.sender]
        return [m.uid for m in mine if not m.starred], sum(m.starred for m in mine), b"1"

    def move_batch(self, folder, uids, validity, role):
        if self.fail_move:
            raise MailError("offline")
        self.calls.append(("move", folder, len(uids), role))
        self.mail["Trash"] += [m for m in self.mail[folder] if m.uid in uids]
        self.mail[folder] = [m for m in self.mail[folder] if m.uid not in uids]

    def send(self, message):
        self.sent.append(message)

    def save_sent(self, message):
        pass


class App(GmailApp):
    def make_client(self, account, secret=None):
        return Mailbox(account, secret)


def scan(client, limit=2000, stopped=None):
    return insights.scan_mailbox(client, limit, lambda *_: None, stopped or threading.Event())
