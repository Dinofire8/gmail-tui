"""What an assistant can do with your mail.

There is no way here to send, to delete for good, to open links or to change settings.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from gmail_tui import autopilot, compose, drafts, people
from gmail_tui.autopilot import MANUAL, Item, Rule, Run
from gmail_tui.autopilot_run import InboxMail, _awake, apply, undo
from gmail_tui.client import Folder, MailClient
from gmail_tui.codes import find_code
from gmail_tui.later import snoozed_now
from gmail_tui.models import Email, Summary, clean, parse_sender, split_addresses
from gmail_tui.plaintext import URL
from gmail_tui.rule_text import Known, names_of, read_rule, write_rule

MOST_LISTED = 100
MOST_CHANGED = 200  # messages in one go
MOST_SURVEYED = 2000
LONGEST = 12_000  # characters of one message
SHOWN = 12  # lines in a question
ACTIONS = {
    "archive": ("Archive", {"move": "archive"}),
    "trash": ("Move to Trash", {"move": "trash"}),
    "mark_read": ("Mark as read", {"mark_read": True}),
    "star": ("Star", {"star": True}),
}


class NotPossible(Exception):
    """Says why, in words the assistant can pass on."""


@dataclass(frozen=True)
class Place:
    account: str
    folder: Folder
    validity: str
    message: Summary


@dataclass
class Request:
    """Something to do, once the user has agreed to exactly this."""

    account: str
    title: str
    rule: Rule
    items: list[Item]
    left: list[str]  # why other messages stay as they are

    @property
    def question(self) -> str:
        count = len(self.items)
        lines = [f"{self.title}: {count} message{'s' * (count != 1)} in {self.account}?"]
        senders: dict[str, list[Item]] = {}
        for item in self.items:
            senders.setdefault(parse_sender(item.summary.sender)[1].lower(), []).append(item)
        groups = sorted(senders.items(), key=lambda g: -len(g[1]))
        for address, items in groups[:SHOWN]:
            subject = clean(items[0].summary.subject)[:60] or "(no subject)"
            more = f", and {len(items) - 1} more" if len(items) > 1 else ""
            lines.append(f"• {clean(address)[:60] or 'Unknown sender'}: “{subject}”{more}")
        if rest := groups[SHOWN:]:
            lines.append(f"• {sum(len(i) for _, i in rest)} messages from {len(rest)} other senders")
        return "\n".join(lines + self.left)


def hide_secrets(email: Email) -> str:
    """The text without sign-in codes, and links cut down to their site.

    Links in mail can reset a password or sign someone in, so an assistant never sees them.
    """
    def site(match: re.Match) -> str:
        try:
            return f"[link to {urlsplit(match[0]).hostname or 'a site'}]"
        except ValueError:
            return "[link]"

    text = URL.sub(site, email.body)
    if code := find_code(email):
        text = text.replace(code, "[sign-in code hidden]")
    return text


class Mailbox:
    def __init__(self, clients: Callable[[], dict[str, MailClient]], opened: dict | None = None) -> None:
        self._clients = clients
        self.opened = opened or {}
        self.places: dict[str, Place] = {}  # by the short id the assistant uses
        self.ids: dict[tuple, str] = {}
        self.inboxes: dict[str, InboxMail] = {}

    # --- finding things ---

    def accounts(self) -> list[str]:
        return list(self._clients())

    def client(self, account: str = "") -> MailClient:
        clients = self._clients()
        if not clients:
            raise NotPossible("No account is set up yet. Add one in gmail-tui first.")
        if account and account not in clients:
            raise NotPossible(f"There's no account {account}. There are: {', '.join(clients)}")
        return clients[account or next(iter(clients))]

    def _inbox(self, account: str) -> InboxMail:
        client = self.client(account)
        if account not in self.inboxes or self.inboxes[account].client is not client:
            self.inboxes[account] = InboxMail(client)
        return self.inboxes[account]

    def _folder(self, client: MailClient, name: str) -> Folder:
        folders = client.folders()
        wanted = name.casefold()
        for folder in folders:
            if wanted in (folder.role, folder.label.casefold(), folder.name.casefold()):
                return folder
        raise NotPossible(f"There's no folder {name}. There are: {', '.join(f.label for f in folders)}")

    def _id(self, place: Place) -> str:
        key = place.account, place.folder.name, place.validity, place.message.uid
        if key not in self.ids:
            self.ids[key] = f"m{len(self.ids) + 1}"
        self.places[self.ids[key]] = place
        return self.ids[key]

    def _place(self, ident: str) -> Place:
        if ident not in self.places:
            raise NotPossible(f"There's no message {ident}. List or search the mail again to get ids.")
        return self.places[ident]

    # --- reading ---

    def folders(self, account: str = "") -> list[str]:
        return [f.label for f in self.client(account).folders()]

    def list_mail(
        self, account: str = "", folder: str = "inbox", search: str = "", limit: int = 30, skip: int = 0
    ) -> dict:
        client = self.client(account)
        where = self._folder(client, folder)
        found, more = client.list_messages(
            where.name, max(1, min(limit, MOST_LISTED)), max(0, skip), search
        )
        validity = client.validity(where.name)
        email = client.account.email
        return {
            "account": email, "folder": where.label, "more": more,
            "messages": [self._row(Place(email, where, validity, m)) for m in found],
        }

    def _row(self, place: Place) -> dict:
        m = place.message
        subject = m.subject
        if code := find_code(Email(subject=subject)):
            subject = subject.replace(code, "[sign-in code hidden]")
        return {
            "id": self._id(place), "from": m.sender, "subject": subject,
            "date": f"{m.date:%Y-%m-%d %H:%M}", "unread": m.unread, "starred": m.starred,
            "newsletter_or_automatic": m.bulk,
        }

    def _emails(self, place: Place) -> tuple[list[Email], int]:
        client = self.client(place.account)
        if client.validity(place.folder.name) != place.validity:
            raise NotPossible("The folder changed on the server. List the mail again.")
        return client.read_thread(place.folder.name, [place.message.uid], place.message.thread_key)

    def read(self, ident: str) -> dict:
        """A conversation, newest message first."""
        emails, omitted = self._emails(self._place(ident))
        return {
            "older_messages_left_out": omitted,
            "messages": [self._shown(email) for email in emails],
        }

    @staticmethod
    def _shown(email: Email) -> dict:
        text = hide_secrets(email)
        subject = email.subject
        if code := find_code(email):
            subject = subject.replace(code, "[sign-in code hidden]")
        return {
            "from": email.sender, "to": email.to, "cc": email.cc, "date": email.date,
            "subject": subject, "text": text[:LONGEST], "cut_short": len(text) > LONGEST,
            "attachments": [a.filename for a in email.attachments],
        }

    def open_conversation(self) -> dict:
        """What was open in the app when it started the assistant."""
        if not self.opened:
            raise NotPossible("No conversation was open. Ask which one is meant, or search for it.")
        client = self.client(self.opened["account"])
        where = next((f for f in client.folders() if f.name == self.opened["folder"]), None)
        if where is None:
            raise NotPossible("That folder is gone.")
        found = client.find_thread(where.name, self.opened["thread"])
        if not found:
            raise NotPossible("That conversation has moved. Search for it.")
        newest = max(found, key=lambda m: m.date)
        place = Place(client.account.email, where, client.validity(where.name), newest)
        ident = self._id(place)
        return {"id": ident, **self.read(ident)}

    def survey(self, account: str = "", newest: int = 500) -> dict:
        """Who fills the inbox."""
        account = self.client(account).account.email
        items, total = self._inbox(account).read(newest=max(1, min(newest, MOST_SURVEYED)))
        by_sender: dict[str, list[Summary]] = {}
        for item in items:
            by_sender.setdefault(parse_sender(item.summary.sender)[1].lower(), []).append(item.summary)
        top = sorted(by_sender.items(), key=lambda g: -len(g[1]))[:40]
        return {
            "account": account, "looked_at": len(items), "in_inbox": total,
            "unread": sum(i.summary.unread for i in items),
            "starred": sum(i.summary.starred for i in items),
            "senders": [
                {
                    "address": address, "messages": len(mail), "unread": sum(m.unread for m in mail),
                    "newsletter_or_automatic": any(m.bulk for m in mail),
                    "newest": f"{max(m.date for m in mail):%Y-%m-%d}",
                } for address, mail in top
            ],
        }

    # --- organizing ---

    def plan(self, action: str, ids: list[str], move_to: str = "") -> Request:
        """Look up exactly what would change. Nothing is changed yet."""
        places = [self._place(ident) for ident in dict.fromkeys(ids)]
        if not places:
            raise NotPossible("Name at least one message.")
        if len(places) > MOST_CHANGED:
            raise NotPossible(f"That's too many at once. The most is {MOST_CHANGED}.")
        if len({p.account for p in places}) > 1:
            raise NotPossible("These are in different accounts. Do one account at a time.")
        if len({p.validity for p in places}) > 1:
            raise NotPossible("The inbox changed on the server. List the mail again.")
        if any(p.folder.role != "inbox" for p in places):
            raise NotPossible("Only mail in the inbox can be organized.")
        account = places[0].account
        return self._request(
            account, action, move_to, self._inbox(account).pick([p.message.uid for p in places], places[0].validity),
            len(places),
        )

    def plan_senders(self, action: str, senders: list[str], account: str = "", move_to: str = "") -> Request:
        """The same for all inbox mail from some addresses, the newest first."""
        account = self.client(account).account.email
        wanted = {s.strip().lower() for s in senders}
        items, _ = self._inbox(account).read(newest=MOST_SURVEYED)
        found = [i for i in reversed(items) if parse_sender(i.summary.sender)[1].lower() in wanted]
        request = self._request(account, action, move_to, found[:MOST_CHANGED], len(found[:MOST_CHANGED]))
        if len(found) > MOST_CHANGED:
            request.left.append(f"{len(found) - MOST_CHANGED} older ones would be left for another time.")
        return request

    def _request(self, account: str, action: str, move_to: str, items: list[Item], asked: int) -> Request:
        if action == "move":
            target = self._folder(self.client(account), move_to)
            if target.role in ("inbox", "sent", "drafts", "spam", "starred", "all"):
                raise NotPossible(f"Mail can't be moved to {target.label}.")
            title = f"Move to {target.label}"
            does = {"move": "folder", "folder": target.name, "label": target.label}
            if target.role in ("trash", "archive"):
                title, does = ACTIONS[target.role]
        elif action in ACTIONS:
            title, does = ACTIONS[action]
        else:
            raise NotPossible(f"There's no action {action}.")
        rule, left = Rule(**does), []
        if asked > len(items):
            left.append(f"{asked - len(items)} are no longer in the inbox.")
        awake = _awake(items, snoozed_now(account))
        if snoozed := len(items) - len(awake):
            left.append(f"{snoozed} snoozed will be left alone.")
        if rule.move:
            starred = {i.summary.thread_key for i in awake if i.summary.starred}
            free = [i for i in awake if i.summary.thread_key not in starred]
            if kept := len(awake) - len(free):
                left.append(f"{kept} starred will be left alone.")
            awake = free
        chosen = [i for i in awake if autopilot.effects(rule, i)]
        if not chosen:
            raise NotPossible(" ".join(["There's nothing to change.", *left]))
        return Request(account, title, rule, chosen, left)

    def carry_out(self, request: Request) -> dict:
        """Do it, and put it in Autopilot's activity log, where the user can undo it."""
        mail = self._inbox(request.account)
        with autopilot.running(request.account, 20) as mine:
            if not mine:
                raise NotPossible("Autopilot is busy. Try again in a moment.")
            run, error = apply(mail, request.rule, request.items, MANUAL, time.time())
            run = Run("", f"Assistant: {request.title}", MANUAL, run.at, run.items)
            if run.items:
                with autopilot.changing(request.account, create=True) as book:
                    book.record(run)
        return {
            "changed": len(run.items), "undo_id": run.id if run.items else "",
            "left_alone": request.left, "problem": error,
        }

    def undo(self, undo_id: str) -> dict:
        for account in self.accounts():
            if any(r.id == undo_id for r in autopilot.load(account).log):
                count, problems = undo(self._inbox(account), undo_id)
                return {"put_back": count, "problems": problems}
        raise NotPossible("There's nothing with that id to undo.")

    def suggest_rule(self, sentence: str, account: str = "") -> dict:
        """Save a rule that only practices. The user has to switch it on."""
        client = self.client(account)
        email = client.account.email
        rule = read_rule(sentence, Known(email, names_of(people.load(email)), client.folders()))
        rule.on, rule.since = False, int(time.time())
        with autopilot.changing(email, create=True) as book:
            if any(old.same_as(rule) for old in book.rules):
                raise NotPossible("There's already a rule like that.")
            book.put(rule)
        return {"rule": write_rule(rule), "state": "practicing, changes nothing until the user switches it on"}

    # --- writing ---

    def save_draft(
        self, body: str, to: str = "", cc: str = "", subject: str = "", reply_to: str = "",
        reply_all: bool = False, account: str = "",
    ) -> dict:
        """Save a message to Drafts. Nothing here can send it."""
        if reply_to:
            place = self._place(reply_to)
            owner = self.client(place.account).account
            newest = self._emails(place)[0][0]
            draft = compose.reply(newest, owner.email, reply_all)
            draft.to, draft.cc, draft.subject = to or draft.to, cc or draft.cc, subject or draft.subject
        else:
            owner = self.client(account).account
            draft = compose.Draft(to=to, cc=cc, subject=subject)
        draft = compose.with_signature(draft, owner.signature)
        draft.to, draft.cc, draft.subject = clean(draft.to), clean(draft.cc), clean(draft.subject)
        draft.body = clean(body, multiline=True).strip("\n") + draft.body
        with drafts.create() as held:
            held.save(drafts.Saved(owner.email, draft, saved_at=time.time()))
        recipients = [address for _, address in split_addresses(draft.to, draft.cc)]
        return {"saved_in": "Drafts in gmail-tui", "account": owner.email, "to": recipients, "subject": draft.subject}
