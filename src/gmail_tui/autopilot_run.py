"""Carrying out mail rules on the server, and taking it back."""

import email
import email.policy
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from gmail_tui import autopilot
from gmail_tui.autopilot import (
    DONE, KEEP_KEYS, MANUAL, ON, PRACTICE, UNDONE, UNSURE, WOULD, Entry, Item, Plan, Rule, Run, State,
)
from gmail_tui.client import (
    HEADERS, Folder, MailClient, MailError, _uid, parse_fetch, quote, uid_set,
)
from gmail_tui.later import lasting_key, snoozed_now
from gmail_tui.models import Thread, _header, display_name
from gmail_tui.rule_text import write_rule

BATCH = 50
PAGE = 500
FIELDS = f"BODY.PEEK[HEADER.FIELDS ({HEADERS} CC)]"
FLAGS = {"read": "\\Seen", "star": "\\Flagged"}


def _expand(uids: str) -> list[int]:
    """“4,7:9” as numbers."""
    found = []
    for part in uids.split(","):
        first, _, last = part.partition(":")
        found += range(int(first), int(last or first) + 1)
    return found


class InboxMail:
    """The inbox of one account. Headers are read once and remembered."""

    def __init__(self, client: MailClient) -> None:
        self.client = client
        self.validity = ""
        self.known: dict[int, Item] = {}

    def _open(self, conn, folder: str) -> str:
        # Not a fresh select: that would let other screens act on outdated UIDs.
        self.client._select(conn, folder)
        conn.noop()  # brings news about a folder that was already open
        return self.client._validity[folder].decode("ascii", "replace")

    def _flags(self, conn, uids: list[int]) -> dict[int, set[str]]:
        found = {}
        for start in range(0, len(uids), PAGE):
            data = self.client._ok(conn.uid("FETCH", uid_set(uids[start:start + PAGE]), "(UID FLAGS)"))
            for row in data:
                line = row[0] if isinstance(row, tuple) else row or b""
                if (flags := re.search(rb"FLAGS \((.*?)\)", line)) and _uid(line):
                    found[_uid(line)] = {f.lower() for f in flags[1].decode("ascii", "replace").split()}
        return found

    def _find(self, conn, *criteria: str) -> list[int]:
        data = self.client._ok(conn.uid("SEARCH", *criteria))
        return sorted(map(int, (data[0] or b"").split()))

    def _item(self, meta: bytes, raw: bytes) -> Item:
        headers = email.message_from_bytes(raw, policy=email.policy.default)
        return Item(self.client._summary(meta, raw), _header(headers, "Message-ID"), _header(headers, "Cc"))

    def read(self, after: int = 0, newest: int = 0) -> tuple[list[Item], int]:
        """Messages with a higher UID than `after`, oldest first, and how many there are."""
        inbox = self.client.folder("inbox").name

        def action(conn):
            validity = self._open(conn, inbox)
            if validity != self.validity:
                self.validity, self.known = validity, {}
            uids = [u for u in self._find(conn, "UID", f"{after + 1}:*", "UNDELETED") if u > after]
            return self._load(conn, uids[-newest:] if newest else uids), len(uids)

        return self.client._run(action)

    def pick(self, uids: list[int], validity: str) -> list[Item]:
        """These messages, without the ones that have left the inbox."""
        inbox = self.client.folder("inbox").name

        def action(conn):
            now = self._open(conn, inbox)
            if now != validity:
                raise MailError("The inbox changed on the server. List the mail again.")
            if now != self.validity:
                self.validity, self.known = now, {}
            return self._load(conn, uids)

        return self.client._run(action)

    def _load(self, conn, chosen: list[int]) -> list[Item]:
        flags = self._flags(conn, chosen)
        missing = [u for u in chosen if u not in self.known]
        extra = " X-GM-THRID" if self.client._gmail else ""
        for start in range(0, len(missing), PAGE):
            data = self.client._ok(conn.uid(
                "FETCH", uid_set(missing[start:start + PAGE]), f"(UID FLAGS INTERNALDATE{extra} {FIELDS})",
            ))
            for row in parse_fetch(data):
                item = self._item(*row)
                self.known[item.uid] = item
        for uid, now in flags.items():
            if uid in self.known:
                self.known[uid].summary.unread = "\\seen" not in now
                self.known[uid].summary.starred = "\\flagged" in now
        return [self.known[u] for u in chosen if u in self.known and u in flags]

    def newest_uid(self) -> int:
        inbox = self.client.folder("inbox").name

        def action(conn):
            validity = self._open(conn, inbox)
            if validity != self.validity:
                self.validity, self.known = validity, {}
            return max(self._find(conn, "UID", "*"), default=0)

        return self.client._run(action)

    def target(self, rule: Rule) -> Folder | None:
        if not rule.move:
            return None
        if rule.move == "folder":
            found = next((f for f in self.client.folders() if f.name == rule.folder), None)
        else:
            found = self.client.folder(rule.move)
            if not found and rule.move == "archive":
                found = self.client.folder("all")
        if not found:
            raise MailError(f"There's no {rule.label or rule.move} folder any more.")
        return found

    def _move(self, conn, uids: list[int], folder: str) -> dict[int, tuple[int, str]]:
        """Move messages, returning their new UID and its validity where the server says."""
        conn.response("COPYUID")  # clear an old answer
        self._move_command(conn, uid_set(uids), folder)
        answer = conn.response("COPYUID")[1]
        try:
            validity, old, new = answer[-1].decode().split()
            return {a: (b, validity) for a, b in zip(_expand(old), _expand(new), strict=True)}
        except (AttributeError, IndexError, TypeError, ValueError):
            return {}

    def _move_command(self, conn, chosen: str, folder: str) -> None:
        ok = self.client._ok
        if "MOVE" in conn.capabilities:
            ok(conn.uid("MOVE", chosen, quote(folder)))
            return
        ok(conn.uid("COPY", chosen, quote(folder)))
        ok(conn.uid("STORE", chosen, "+FLAGS", "(\\Deleted)"))
        if "UIDPLUS" in conn.capabilities:
            ok(conn.uid("EXPUNGE", chosen))

    def carry_out(self, rule: Rule, items: list[Item]) -> tuple[list[Entry], str]:
        """Do what the rule says to exactly these messages, and say what happened.

        Flags are read again right before, so mail that was starred meanwhile stays.
        An error doesn't raise: part of the work may be done and has to be logged.
        """
        inbox, validity = self.client.folder("inbox").name, self.validity
        by_uid = {i.uid: i for i in items}
        changed: dict[int, list[str]] = {}
        moving: set[int] = set()
        moved: dict[int, tuple[int, str]] = {}
        finished = False

        def action(conn):
            nonlocal finished
            if self._open(conn, inbox) != validity:
                raise MailError("The inbox changed on the server. Nothing more was done.")
            flags = self._flags(conn, list(by_uid))
            uids = [u for u in by_uid if u in flags and not (rule.move and "\\flagged" in flags[u])]
            for name, wanted in (("read", rule.mark_read), ("star", rule.star)):
                chosen = [u for u in uids if FLAGS[name].lower() not in flags[u]] if wanted else []
                if chosen:
                    for uid in chosen:
                        changed.setdefault(uid, []).append(name)
                    self.client._ok(conn.uid("STORE", uid_set(chosen), "+FLAGS", f"({FLAGS[name]})"))
            if target and uids:
                moving.update(uids)
                moved.update(self._move(conn, uids, target.name))
            finished = True

        error, target = "", None
        try:
            target = self.target(rule)
            self.client._run(action)
        except Exception as problem:
            error = str(problem) or type(problem).__name__
        entries = []
        for uid in [u for u in by_uid if u in changed or u in moving]:
            item, mail = by_uid[uid], by_uid[uid].summary
            entry = Entry(
                display_name(mail.sender), mail.subject[:200], int(mail.date.timestamp()), item.key,
                item.message_id, list(dict.fromkeys(changed.get(uid, []))), inbox, "Inbox", uid, validity,
                DONE if finished else UNSURE,
            )
            if finished:
                self._update_saved(rule, entry, target)
            if uid in moving:
                entry.folder, entry.label = target.name, target.label
                entry.uid, entry.validity = moved.get(uid, (0, ""))
            entries.append(entry)
        return entries, error

    def _update_saved(self, rule: Rule, entry: Entry, target: Folder | None) -> None:
        """Keep the copy of the mailbox on this computer in step."""
        saved = getattr(self.client, "store", None)
        if saved is None:
            return
        for name in entry.changed:
            saved.set_flag(entry.folder, [entry.uid], "", FLAGS[name], True)
        if target:
            saved.remove(entry.folder, [entry.uid], "", rule.move == "trash")

    # --- undo ---

    def _locate(self, conn, entry: Entry, folder: str) -> int:
        validity = self._open(conn, folder)
        if entry.uid and entry.validity == validity:
            data = self.client._ok(conn.uid("FETCH", str(entry.uid), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"))
            for meta, raw in parse_fetch(data):
                headers = email.message_from_bytes(raw, policy=email.policy.default)
                if _uid(meta) == entry.uid and _header(headers, "Message-ID") == entry.message_id:
                    return entry.uid
        if entry.message_id.isascii() and entry.message_id:
            return max(self._find(conn, "HEADER", "Message-ID", quote(entry.message_id), "UNDELETED"), default=0)
        return 0

    def put_back(self, entry: Entry) -> None:
        """Undo one message: back to the inbox, with the flags it had."""
        inbox = self.client.folder("inbox").name
        every = self.client.folder("all")

        def action(conn):
            folder = entry.folder
            uid = self._locate(conn, entry, folder)
            if not uid and entry.state == UNSURE and folder != inbox:
                folder = inbox  # it never left
                uid = self._locate(conn, entry, folder)
            if not uid:
                raise MailError(f"“{entry.subject or '(no subject)'}” isn't in {entry.label} any more.")
            for name in entry.changed:
                self.client._ok(conn.uid("STORE", str(uid), "-FLAGS", f"({FLAGS[name]})"))
            if folder == inbox:
                return
            if every and every.name == folder:
                # In Gmail this is where all mail lives, so it only gets its inbox label back.
                self.client._ok(conn.uid("COPY", str(uid), quote(inbox)))
            else:
                self._move_command(conn, str(uid), inbox)

        self.client._run(action)
        saved = getattr(self.client, "store", None)
        if saved is not None and entry.uid:
            if entry.folder != inbox:
                saved.remove(entry.folder, [entry.uid], "")
            for name in entry.changed if entry.folder == inbox else []:
                saved.set_flag(inbox, [entry.uid], "", FLAGS[name], False)


# --- running rules ---


@dataclass
class Report:
    done: list[Run] = field(default_factory=list)
    held: list[Rule] = field(default_factory=list)  # newly paused
    errors: list[str] = field(default_factory=list)


def _new_for(rule: Rule, state: State, items: list[Item], left_alone: set[str]) -> list[Item]:
    """What a rule hasn't judged yet: mail that came in since it was made or switched on."""
    handled = set(state.handled)
    return [
        i for i in items
        if i.uid > state.start and i.summary.date.timestamp() >= rule.since
        and i.key not in handled and i.key not in left_alone
    ]


def _entry(item: Item) -> Entry:
    mail = item.summary
    return Entry(
        display_name(mail.sender), mail.subject[:200], int(mail.date.timestamp()), item.key,
        item.message_id, state=WOULD,
    )


def _finish(address: str, rule: Rule, run: Run | None, judged: int, error: str = "", held: int = 0) -> bool:
    """Save how far a rule got. False if it was changed or removed meanwhile."""
    with autopilot.changing(address) as book:
        current = book.rule(rule.id)
        if run and run.items:
            book.record(run)
        if current is None or current.since != rule.since:
            return False
        state = book.state(rule)
        if run:
            state.handled = (state.handled + [e.key for e in run.items])[-KEEP_KEYS:]
        if judged and not rule.older:  # a rule about age looks again later
            state.start = max(state.start, judged)
        state.error, state.held = error, held
        return True


def _still(address: str, rule: Rule) -> bool:
    return autopilot.load(address).rule(rule.id) == rule


def run_rules(mail: InboxMail, now: float | None = None) -> Report:
    """Judge newly arrived mail by every rule, in their order."""
    now, report = now or time.time(), Report()
    address = mail.client.account.email
    with autopilot.running(address) as mine:
        if not mine or not autopilot.load(address).rules:
            return report
        newest = mail.newest_uid()
        with autopilot.changing(address) as book:
            for rule in book.rules:
                state = book.state(rule)
                if state.since != rule.since or state.validity != mail.validity:
                    # Everything that's here now was here before the rule.
                    handled = state.handled if state.since == rule.since else []
                    book.states[rule.id] = State(rule.since, mail.validity, newest, handled)
            rules, left_alone = book.rules, set(book.left_alone)
            states = {r.id: book.state(r) for r in rules}
        active = [r for r in rules if not states[r.id].held]
        if not active:
            return report
        first = min(states[r.id].start for r in active)
        if first >= newest:
            return report
        items, _ = mail.read(after=first)
        judged = max((i.uid for i in items), default=0)
        items = _awake(items, snoozed_now(address))
        for rule in active:
            found = plan(rule, states[rule.id], items, left_alone, now).items
            if not rule.on:
                run = Run(rule.id, write_rule(rule), PRACTICE, int(now), [_entry(i) for i in found])
                _finish(address, rule, run, judged)
                continue
            if len(found) > rule.cap:
                if _finish(address, rule, None, 0, held=len(found)):
                    report.held.append(rule)
                continue
            run, error = apply(mail, rule, found, ON, now)
            _finish(address, rule, run, 0 if error else judged, error)
            if run.items:
                report.done.append(run)
            if error:
                report.errors.append(error)
            items = _after(rule, items, run)
    return report


def _awake(items: list[Item], hidden: set[str]) -> list[Item]:
    """Without snoozed mail, which should still be there when its time comes."""
    return [i for i in items if lasting_key(Thread(i.summary.thread_key, [i.summary])) not in hidden]


def plan(rule: Rule, state: State, items: list[Item], left_alone: set[str], now: float) -> Plan:
    fresh = {i.uid for i in _new_for(rule, state, items, left_alone)}
    whole = autopilot.plan(rule, items, now)  # sees starred mail in the same conversation
    return Plan([i for i in whole.items if i.uid in fresh], whole.starred)


def _after(rule: Rule, items: list[Item], run: Run) -> list[Item]:
    """The inbox as the next rule should see it."""
    keys = {e.key for e in run.items}
    if rule.move:
        return [i for i in items if i.key not in keys]
    for item in items:
        if item.key in keys:
            item.summary.unread = item.summary.unread and not rule.mark_read
            item.summary.starred = item.summary.starred or rule.star
    return items


def apply(
    mail: InboxMail, rule: Rule, items: list[Item], kind: str, now: float,
    progress: Callable[[int], bool] = lambda done: True,
) -> tuple[Run, str]:
    """Carry out a rule in batches, until done, stopped by `progress`, or an error."""
    run, error = Run(rule.id, write_rule(rule), kind, int(now), []), ""
    address = mail.client.account.email
    for start in range(0, len(items), BATCH):
        if not progress(start):
            break
        if kind == ON and not _still(address, rule):
            break  # switched off or changed while this was running
        entries, error = mail.carry_out(rule, items[start:start + BATCH])
        run.items += entries
        if error:
            break
    return run, error


def held_mail(mail: InboxMail, rule: Rule, now: float) -> Plan:
    """What a paused rule is waiting to do."""
    address = mail.client.account.email
    book = autopilot.load(address)
    state = book.state(rule)
    items, _ = mail.read(after=state.start)
    return plan(rule, state, _awake(items, snoozed_now(address)), set(book.left_alone), now)


def survey(mail: InboxMail, rule: Rule, newest: int, now: float) -> tuple[Plan, int, int]:
    """What a rule matches in the inbox as it is, how many were read, and how many there are."""
    items, total = mail.read(newest=newest)
    awake = _awake(items, snoozed_now(mail.client.account.email))
    return autopilot.plan(rule, awake, now), len(items), total


def run_by_hand(mail: InboxMail, rule: Rule, items: list[Item], progress) -> tuple[Run, str]:
    """Carry out a rule on messages the user has agreed to, whatever its cap or mode."""
    address = mail.client.account.email
    with autopilot.running(address, 20) as mine:
        if not mine:
            return Run(rule.id, "", MANUAL, 0, []), "Autopilot is busy. Try again in a moment."
        run, error = apply(mail, rule, items, MANUAL, time.time(), progress)
        _finish(address, rule, run, 0, error, held=autopilot.load(address).state(rule).held)
    return run, error


def let_go(address: str, rule: Rule, items: list[Item]) -> None:
    """End a pause: these messages are dealt with, and the rule carries on."""
    with autopilot.changing(address) as book:
        if book.rule(rule.id):
            state = book.state(rule)
            state.handled = (state.handled + [i.key for i in items])[-KEEP_KEYS:]
            state.held = 0


def undo(mail: InboxMail, run_id: str, keys: set[str] | None = None) -> tuple[int, list[str]]:
    """Put back the messages of one run, or some of them. Returns how many, and what went wrong."""
    address = mail.client.account.email
    run = next((r for r in autopilot.load(address).log if r.id == run_id), None)
    wanted = [e for e in run.items if e.undoable and (keys is None or e.key in keys)] if run else []
    count, problems = 0, []
    with autopilot.running(address, 20) as mine:
        if not mine:
            return 0, ["Autopilot is busy. Try again in a moment."]
        # Before anything moves, so no rule takes it straight away again.
        with autopilot.changing(address) as book:
            book.left_alone = (book.left_alone + [e.key for e in wanted])[-KEEP_KEYS:]
        for entry in wanted:
            try:
                mail.put_back(entry)
            except Exception as error:
                problems.append(str(error) or type(error).__name__)
                if not isinstance(error, MailError) or "Can't reach" in str(error):
                    break
                continue
            count += 1
            with autopilot.changing(address) as book:
                for saved in book.log:
                    if saved.id == run_id:
                        for item in saved.items:
                            if item.key == entry.key:
                                item.state = UNDONE
    return count, problems
