"""Reading the headers of recent mail, and what they say about the mailbox."""

import math
import statistics
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import astuple, dataclass, field
from datetime import date, datetime, timedelta

from gmail_tui import localdata
from gmail_tui.client import Folder, MailClient
from gmail_tui.models import Summary, parse_sender, split_addresses

PAGE = 250
LIMITS = [2000, 5000, 10000, 25000]  # messages per folder
DAY = 86400
REPLY_WINDOW = 30 * DAY  # a later answer isn't really a reply
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


@dataclass
class Record:
    """One message, reduced to what the statistics need."""

    folder: str
    uid: int
    when: int
    sent: bool
    address: str  # the sender, or for sent mail the first recipient
    name: str
    others: list[tuple[str, str]]  # further recipients of sent mail
    subject: str
    thread: str
    unread: bool = False
    bulk: bool = False

    @classmethod
    def from_summary(cls, message: Summary, folder: str, sent: bool) -> "Record":
        people = split_addresses(message.to) if sent else [parse_sender(message.sender)]
        people = [(name, address.lower()) for name, address in people] or [("", "")]
        return cls(
            folder, message.uid, int(message.date.timestamp()), sent,
            people[0][1], people[0][0], people[1:50] if sent else [],
            message.subject[:200], message.thread_key, message.unread, message.bulk,
        )


@dataclass
class Scan:
    records: list[Record] = field(default_factory=list)  # newest first
    # For each sender's newest mail: folder, uid and its List-Unsubscribe header.
    lists: dict[str, tuple[str, int, str]] = field(default_factory=dict)
    scanned: int = 0
    limit: int = LIMITS[0]
    since: int = 0  # received mail before this wasn't read; 0 if all of it was

    @property
    def received(self) -> list[Record]:
        return [r for r in self.records if not r.sent]


def load(email: str) -> Scan | None:
    data = localdata.load("scan", email)
    try:
        records = [Record(*row) for row in data["records"]]
        for record in records:
            record.others = [(name, address) for name, address in record.others]
        lists = {k: (v[0], v[1], v[2]) for k, v in data["lists"].items()}
        return Scan(records, lists, data["scanned"], data["limit"], data["since"])
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return None


def save(email: str, scan: Scan) -> None:
    localdata.save("scan", email, {
        "records": [astuple(r) for r in scan.records], "lists": scan.lists,
        "scanned": scan.scanned, "limit": scan.limit, "since": scan.since,
    })


def drop(email: str, folder: str, uids: list[int]) -> None:
    """Forget messages that were moved away."""
    if scan := load(email):
        gone = set(uids)
        scan.records = [r for r in scan.records if r.folder != folder or r.uid not in gone]
        save(email, scan)


def folders_to_scan(folders: list[Folder]) -> list[Folder]:
    """All Mail covers everything received; without it, use the inbox and archive."""
    by_role = {f.role: f for f in reversed(folders) if f.role}
    roles = ["all"] if "all" in by_role else ["inbox", "archive"]
    return [by_role[role] for role in (*roles, "sent") if role in by_role]


def scan_mailbox(
    client: MailClient, limit: int,
    progress: Callable[[str, int], None], stopped: threading.Event,
) -> Scan:
    """Read headers page by page. If stopped, returns what was read so far."""
    scan = Scan(scanned=int(time.time()), limit=limit)
    pages: dict[str, dict[int, Summary]] = {}
    folders = folders_to_scan(client.folders())
    for folder in folders:
        found = pages[folder.name] = {}
        offset, more = 0, True
        while more and offset < limit and not stopped.is_set():
            size = min(PAGE, limit - offset)
            messages, more = client.list_messages(folder.name, size, offset)
            # New mail shifts the pages, so the same message can appear twice.
            found.update((m.uid, m) for m in messages if m.date.year > 1970)
            offset += size
            progress(folder.label, len(found))
            time.sleep(0.02)  # let a waiting mail operation have the connection
        if more and found and folder.role != "sent":
            oldest = min(int(m.date.timestamp()) for m in found.values())
            scan.since = max(scan.since, oldest)

    mine = {client.account.email.lower()}
    for folder in folders:
        if folder.role == "sent":
            mine |= {parse_sender(m.sender)[1].lower() for m in pages[folder.name].values()} - {""}
    newest: dict[str, int] = {}
    for folder in folders:
        sent = folder.role == "sent"
        for message in pages[folder.name].values():
            record = Record.from_summary(message, folder.name, sent)
            # All Mail also holds your own messages and drafts.
            if not record.address or (not sent and record.address in mine):
                continue
            scan.records.append(record)
            header = message.list_unsubscribe
            if header and not sent and record.when > newest.get(record.address, 0):
                newest[record.address] = record.when
                scan.lists[record.address] = (folder.name, record.uid, header[:4000])
    scan.records.sort(key=lambda r: (r.when, r.uid), reverse=True)
    return scan


# --- statistics ---


@dataclass
class Sender:
    address: str
    name: str
    records: list[Record]  # newest first

    @property
    def label(self) -> str:
        return self.name or self.address

    @property
    def count(self) -> int:
        return len(self.records)

    @property
    def unread(self) -> int:
        return sum(r.unread for r in self.records)

    @property
    def read_share(self) -> float:
        return 1 - self.unread / self.count

    @property
    def bulk(self) -> bool:
        return sum(r.bulk for r in self.records) * 2 >= self.count

    @property
    def last(self) -> int:
        return self.records[0].when

    @property
    def per_month(self) -> float:
        days = max(30, (self.records[0].when - self.records[-1].when) / DAY)
        return self.count / days * 30


def by_sender(records: list[Record]) -> list[Sender]:
    """Senders of received mail, the most frequent first."""
    groups: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        if not record.sent:
            groups[record.address].append(record)
    senders = [
        Sender(address, next((r.name for r in items if r.name), ""), items)
        for address, items in groups.items()
    ]
    return sorted(senders, key=lambda s: (-s.count, s.address))


def clutter(records: list[Record]) -> list[Sender]:
    """Senders of bulk mail or mail you never open, the most ignored first."""
    senders = [s for s in by_sender(records) if s.bulk or (s.count >= 3 and not s.read_share)]
    return sorted(senders, key=lambda s: (-(s.unread + s.count / 10), s.address))


def reply_times(records: list[Record]) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    """Seconds you took to answer each person, and seconds they took."""
    threads: dict[str, list[Record]] = defaultdict(list)
    for record in records:
        if not record.bulk:
            threads[record.thread].append(record)
    yours, theirs = defaultdict(list), defaultdict(list)
    for items in threads.values():
        items.sort(key=lambda r: r.when)
        for before, after in zip(items, items[1:]):
            gap = after.when - before.when
            if before.sent == after.sent or gap > REPLY_WINDOW:
                continue
            if after.sent:
                yours[before.address].append(gap)
            else:
                theirs[after.address].append(gap)
    return yours, theirs


def median_reply(times: dict[str, list[int]]) -> int | None:
    gaps = [gap for items in times.values() for gap in items]
    return int(statistics.median(gaps)) if gaps else None


def duration(seconds: float) -> str:
    for size, unit in ((DAY, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size * (1 if unit != "hour" else 0.95):
            count = max(1, round(seconds / size))
            return f"{count} {unit}{'s' if count > 1 else ''}"
    return "under a minute"


def ago(when: int, now: float) -> str:
    days = (datetime.fromtimestamp(now).date() - datetime.fromtimestamp(when).date()).days
    if days < 1:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    return f"{round(days / 30.4)} months ago" if days < 700 else f"{round(days / 365)} years ago"


def per_day(records: list[Record]) -> Counter[date]:
    return Counter(datetime.fromtimestamp(r.when).date() for r in records)


def heat_level(count: int, busy: int) -> int:
    """0 for none, then 1 to 4, where `busy` is a busy day's count."""
    return 0 if not count else min(4, math.ceil(4 * count / max(1, busy)))


def busy_count(days: Counter[date]) -> int:
    """The count only one day in twenty exceeds, so one odd day doesn't dim the rest."""
    counts = sorted(days.values())
    return counts[int(len(counts) * 0.95)] if counts else 1


def sparkline(counts: list[int]) -> str:
    top = max(counts, default=0)
    return "".join("▁▂▃▄▅▆▇█"[round(7 * c / top)] if c else "·" for c in counts)


def monthly(records: list[Record], now: float, months: int = 12) -> list[int]:
    """Messages in each of the last months, the oldest first."""
    today = datetime.fromtimestamp(now)
    counts = [0] * months
    for record in records:
        then = datetime.fromtimestamp(record.when)
        back = (today.year - then.year) * 12 + today.month - then.month
        if 0 <= back < months:
            counts[-1 - back] += 1
    return counts


def covered_days(scan: Scan, now: float) -> int:
    first = scan.since or min((r.when for r in scan.received), default=int(now))
    return (datetime.fromtimestamp(now).date() - datetime.fromtimestamp(first).date()).days + 1


def hour_label(hour: int) -> str:
    return f"{hour % 24:02}:00"


def observations(scan: Scan, still_mailing: list[str], now: float) -> list[str]:
    """Plain sentences about whatever stands out. May contain untrusted names."""
    received = scan.received
    if not received:
        return ["No received mail was found."]
    notes = []
    if still_mailing:
        who = still_mailing[0]
        if len(still_mailing) > 1:
            who += f" and {len(still_mailing) - 1} more"
        notes.append(f"You unsubscribed from {who}, but the mail keeps coming.")

    senders = by_sender(received)
    ignored = [s for s in senders if s.bulk and s.count >= 5 and s.read_share < 0.1]
    if ignored:
        total = sum(s.count for s in ignored)
        notes.append(
            f"{ignored[0].label} has sent {ignored[0].count} messages and you've opened "
            f"{ignored[0].count - ignored[0].unread or 'none'}."
        )
        if len(ignored) > 1:
            share = round(100 * total / len(received))
            notes.append(
                f"{len(ignored)} senders you almost never open make up {share}% of your mail. "
                "Declutter lists them."
            )
    if len(senders) >= 20:
        top = 0
        for index, sender in enumerate(senders, 1):
            top += sender.count
            if top * 2 >= len(received):
                verb = "comes" if index == 1 else "come"
                notes.append(
                    f"Half of your mail {verb} from {index} of {len(senders)} senders."
                    if index > 1 else f"Half of your mail comes from {sender.label}."
                )
                break

    days = per_day(received)
    busiest, count = max(days.items(), key=lambda item: (item[1], item[0]))
    average = len(received) / covered_days(scan, now)
    if count >= 5 and count > 2 * average:
        that_day = Counter(
            r.name or r.address for r in received
            if datetime.fromtimestamp(r.when).date() == busiest
        ).most_common(1)[0]
        text = f"Your busiest day was {busiest:%A}, {busiest:%B} {busiest.day}, with {count} messages"
        notes.append(text + (f", {that_day[1]} of them from {that_day[0]}." if that_day[1] >= 3 else "."))

    yours, theirs = reply_times(scan.records)
    mine, other = median_reply(yours), median_reply(theirs)
    if mine is not None and other is not None:
        faster = "faster than" if mine < other else "slower than" if mine > other else "as fast as"
        notes.append(
            f"You usually reply in {duration(mine)}, {faster} the people you write to "
            f"({duration(other)})."
        )
    names = {s.address: s.label for s in senders}
    regular = [(statistics.median(v), k) for k, v in yours.items() if len(v) >= 3 and k in names]
    if len(regular) > 1:
        gap, address = min(regular)
        notes.append(f"{names[address]} gets your fastest replies: {duration(gap)}.")

    sent = [r for r in scan.records if r.sent]
    late = sum(datetime.fromtimestamp(r.when).hour in (23, 0, 1, 2, 3, 4) for r in sent)
    if len(sent) >= 20 and late * 5 >= len(sent):
        notes.append(f"{round(100 * late / len(sent))}% of what you send goes out after 23:00.")
    weekend = sum(datetime.fromtimestamp(r.when).weekday() >= 5 for r in received)
    if len(received) >= 50 and weekend * 10 < len(received):
        notes.append("Weekends are quiet: less than a tenth of your mail arrives then.")

    today = datetime.fromtimestamp(now).date()
    first = today - timedelta(days=min(365, covered_days(scan, now) - 1))
    longest = run = 0
    for offset in range((today - first).days):
        run = 0 if days[first + timedelta(days=offset)] else run + 1
        longest = max(longest, run)
    if longest >= 3:
        notes.append(f"The longest you went without any mail was {longest} days.")
    return notes or ["Nothing unusual stands out."]
