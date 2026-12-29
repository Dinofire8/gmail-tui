"""The Daily Edition: a front page made from your mail.

Everything is picked by counting simple points, and each item says what it got them for.
"""

import re
import statistics
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from gmail_tui import insights, localdata, people
from gmail_tui.client import MailClient, _uid, parse_fetch
from gmail_tui.insights import DAY, Record, Scan, duration
from gmail_tui.later import lasting_key, snoozed_now
from gmail_tui.models import Summary, Thread, display_name, group_threads, parse_sender, split_addresses
from gmail_tui.people import ROBOT, Person

INBOX_LIMIT, SENT_LIMIT = 300, 150
WAITING_MOST, BRIEFS_MOST, PAST_MOST = 6, 6, 3
WORTH = 4  # points a conversation needs to be waiting for you
URGENT = re.compile(
    r"\b(urgent|asap|deadline|due|overdue|today|tonight|tomorrow|reminder|rsvp|by (?:mon|tues|wednes|thurs|fri)day"
    r"|action required|final notice|expir\w+)\b", re.I,
)
MONTHS_BACK = (6, 3, 1)


@dataclass
class Story:
    title: str
    who: str
    when: int
    why: str
    text: str = ""
    role: str = "inbox"  # the folder it's in
    folder: str = "INBOX"
    uids: list[int] = field(default_factory=list)
    thread: str = ""
    sender: str = ""
    unread: bool = False


@dataclass
class Figure:
    value: str
    label: str
    opens: str = ""  # inbox, insights or people


@dataclass
class Edition:
    day: str
    number: int
    made: int
    lead: Story | None = None
    waiting: list[Story] = field(default_factory=list)
    briefs: list[Story] = field(default_factory=list)
    figures: list[Figure] = field(default_factory=list)
    past: list[Story] = field(default_factory=list)
    past_title: str = ""
    forecast: str = ""
    scanned: bool = False


# --- the day's copy ---


def load(email: str) -> Edition | None:
    data = localdata.load("edition", email)
    try:
        stories = {
            name: [Story(**s) for s in data[name]] for name in ("waiting", "briefs", "past")
        }
        lead = Story(**data["lead"]) if data["lead"] else None
        return Edition(**{
            **data, **stories, "lead": lead, "figures": [Figure(**f) for f in data["figures"]],
        })
    except (KeyError, TypeError, ValueError):
        return None


def save(email: str, edition: Edition) -> None:
    localdata.save("edition", email, asdict(edition))


def is_current(edition: Edition | None, now: float) -> bool:
    return edition is not None and edition.day == datetime.fromtimestamp(now).date().isoformat()


def next_number(previous: Edition | None, now: float) -> int:
    if previous is None:
        return 1
    return previous.number + (not is_current(previous, now))


# --- choosing ---


def merge(scan: Scan | None, fresh: list[Record]) -> list[Record]:
    """The mail history with what was just read, each message once."""
    records = {(r.thread, r.when, r.sent): r for r in (scan.records if scan else [])}
    records.update(((r.thread, r.when, r.sent), r) for r in fresh)
    return sorted(records.values(), key=lambda r: (r.when, r.uid), reverse=True)


def _days(when: int, now: float) -> int:
    return (datetime.fromtimestamp(now).date() - datetime.fromtimestamp(when).date()).days


def points(
    thread: Thread, me: str, everyone: dict[str, Person], answered: dict[str, int], now: float,
) -> list[tuple[int, str]]:
    """Why a conversation may need you, or nothing if it can't."""
    latest = thread.latest
    name, address = parse_sender(latest.sender)
    address, when = address.lower(), int(latest.date.timestamp())
    if not address or address == me.lower() or latest.bulk or ROBOT.search(address):
        return []
    person = everyone.get(address)
    if answered.get(latest.thread_key, 0) > when:
        return []
    if person and person.sent and person.sent[0].when > when:
        return []  # you wrote to them since, maybe in another conversation
    found = []
    who = (person.nickname if person else "") or name.split(",")[0].split(" ")[0] or address
    if person and person.sent:
        count = len(person.sent)
        found.append((3, f"you've written to {who} {count} time{'s' if count > 1 else ''}"))
    if latest.starred:
        found.append((3, "you starred it"))
    if "?" in latest.subject:
        found.append((2, "the subject asks a question"))
    to = [a.lower() for _, a in split_addresses(latest.to)]
    if to == [me.lower()]:
        found.append((2, "it was sent only to you"))
    if latest.unread:
        found.append((2, "you haven't opened it"))
    if match := URGENT.search(latest.subject):
        found.append((2, f"it says “{match[0].lower()}”"))
    if len(thread.messages) > 2:
        found.append((1, f"{len(thread.messages)} messages in the conversation"))
    days = _days(when, now)
    if 2 <= days <= 14:
        found.append((1, f"it has waited {days} days"))
    elif days > 30:
        found.append((-4, "it's old"))
    return found


def _why(found: list[tuple[int, str]], most: int) -> str:
    best = sorted((p for p in found if p[0] > 0), key=lambda p: -p[0])[:most]
    text = ", ".join(reason for _, reason in best)
    return text[:1].upper() + text[1:]


def _story(thread: Thread, why: str, role: str = "inbox", folder: str = "INBOX") -> Story:
    latest = thread.latest
    return Story(
        latest.subject or "(no subject)", display_name(latest.sender), int(latest.date.timestamp()),
        why, "", role, folder, thread.uids, thread.key, latest.sender, thread.unread,
    )


def needs_you(
    threads: list[Thread], me: str, everyone: dict[str, Person], records: list[Record], now: float,
) -> list[Story]:
    """Conversations that wait for you, the likeliest first."""
    answered: dict[str, int] = {}
    for record in records:
        if record.sent:
            answered[record.thread] = max(record.when, answered.get(record.thread, 0))
    ranked = []
    for thread in threads:
        found = points(thread, me, everyone, answered, now)
        if (score := sum(p for p, _ in found)) >= WORTH:
            ranked.append((score, thread.latest.date, thread, found))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [
        _story(thread, _why(found, 3 if not index else 2))
        for index, (_, _, thread, found) in enumerate(ranked[:WAITING_MOST + 1])
    ]


def in_brief(threads: list[Thread], records: list[Record], now: float) -> list[Story]:
    """The newest issue of each newsletter from the last days, the ones you read first."""
    habits = {s.address: s for s in insights.by_sender(records) if s.count >= 4}
    for days in (2, 7):
        seen: dict[str, tuple] = {}
        for thread in threads:
            latest = thread.latest
            address = parse_sender(latest.sender)[1].lower()
            if not latest.bulk or now - latest.date.timestamp() > days * DAY or address in seen:
                continue
            habit = habits.get(address)
            if habit:
                share = habit.read_share
                why = f"You open {round(100 * share)}% of these"
            else:
                share, why = 0.5, "New to you, or rare"
            seen[address] = (share + 0.2 * latest.unread, latest.date, thread, why)
        if len(seen) >= 3:
            break
    ranked = sorted(seen.values(), key=lambda item: item[:2], reverse=True)
    return [_story(thread, why) for _, _, thread, why in ranked[:BRIEFS_MOST]]


def figures(threads: list[Thread], records: list[Record], waiting: int, more: bool, now: float) -> list[Figure]:
    received = [r for r in records if not r.sent]
    today = datetime.fromtimestamp(now).date()
    days = insights.per_day(received)
    found = [Figure(f"{days[today]:,}", "arrived so far today", "inbox")]
    yesterday = today - timedelta(days=1)
    oldest = min(days, default=today)
    earlier = [days[today - timedelta(days=n)] for n in range(2, 30) if today - timedelta(days=n) > oldest]
    note = ""
    if len(earlier) >= 7:
        usual = statistics.mean(earlier)
        note = f", against {usual:.0f} on a usual day"
    found.append(Figure(f"{days[yesterday]:,}", f"arrived yesterday{note}", "insights"))
    unread = sum(t.unread for t in threads)
    found.append(Figure(
        f"{unread:,}", f"unread in the {f'newest {INBOX_LIMIT} of the ' if more else ''}inbox", "inbox",
    ))
    week = [r for r in received if now - r.when < 7 * DAY]
    if week:
        bulk = round(100 * sum(r.bulk for r in week) / len(week))
        found.append(Figure(f"{bulk}%", "of this week's mail was newsletters", "insights"))
        (address, count), = Counter(r.address for r in week).most_common(1)
        if count >= 3:
            name = next((r.name for r in week if r.address == address and r.name), address)
            found.append(Figure(f"{count:,}", f"came from {name}, the busiest sender this week", "insights"))
    sent = sum(r.sent and now - r.when < 7 * DAY for r in records)
    found.append(Figure(f"{sent:,}", "sent by you this week", "insights"))
    recent = [r for r in records if now - r.when < 60 * DAY]
    if (usual := insights.median_reply(insights.reply_times(recent)[0])) is not None:
        found.append(Figure(duration(usual), "is how long your replies usually take", "people"))
    if waiting:
        found.append(Figure(f"{waiting:,}", f"conversation{'s' if waiting > 1 else ''} waiting for you", "people"))
    return found


def forecast(records: list[Record], now: float) -> str:
    """The outlook for today, from the same weekday before."""
    days = insights.per_day([r for r in records if not r.sent])
    today = datetime.fromtimestamp(now).date()
    oldest = min(days, default=today)
    same = [days[today - timedelta(weeks=n)] for n in range(1, 9) if today - timedelta(weeks=n) > oldest]
    if len(same) < 3:
        return ""
    usual = statistics.median(same)
    overall = statistics.median([days[today - timedelta(days=n)] for n in range(1, 57)
                                 if today - timedelta(days=n) > oldest])
    sky = "Calm" if usual < 0.7 * overall else "Heavy mail" if usual > 1.4 * overall else "Steady"
    count = round(usual)
    return f"{sky}, about {count} message{'' if count == 1 else 's'}"


# --- on this day ---


def _shift(day: date, years: int = 0, months: int = 0) -> date | None:
    month = day.month - 1 - months
    try:
        return date(day.year - years + month // 12, month % 12 + 1, day.day)
    except ValueError:
        return None  # there's no such day, as with 29 February


def anniversaries(today: date) -> list[tuple[str, date]]:
    """Days to look back to, with a name, the best first."""
    found = [(f"{n} year{'s' if n > 1 else ''} ago", _shift(today, years=n)) for n in range(1, 11)]
    found += [(f"{n} month{'s' if n > 1 else ''} ago", _shift(today, months=n)) for n in MONTHS_BACK]
    return [(label, day) for label, day in found if day]


def _pick_past(messages: list[Summary], everyone: dict[str, Person]) -> list[Summary]:
    """People before newsletters, and those you've written to before the rest."""
    def rank(message: Summary) -> tuple:
        person = everyone.get(parse_sender(message.sender)[1].lower())
        return message.bulk, not (person and person.sent), not message.starred, -message.date.timestamp()

    unique = {m.thread_key: m for m in sorted(messages, key=rank, reverse=True)}
    return sorted(unique.values(), key=rank)[:PAST_MOST]


def past_from_server(client: MailClient, today: date, everyone: dict[str, Person]) -> tuple[str, list[Story]]:
    """Mail from this day in another year. Asks the server, so no history is needed."""
    folder = client.folder("all") or client.folder("archive") or client.folder("inbox")

    def search(day: date):
        def action(conn):
            client._select(conn, folder.name)
            # Not %b, which follows the computer's language.
            month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1]
            data = client._ok(conn.uid("SEARCH", "ON", f"{day.day}-{month}-{day.year}"))
            uids = (data[0] or b"").split()[-50:]
            if not uids:
                return []
            rows = client._ok(conn.uid(
                "FETCH", b",".join(uids).decode(),
                "(UID FLAGS INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID "
                "REFERENCES IN-REPLY-TO LIST-UNSUBSCRIBE LIST-ID PRECEDENCE)])",
            ))
            return [client._summary(*row) for row in parse_fetch(rows) if _uid(row[0])]

        return client._run(action)

    me = client.account.email.lower()
    for label, day in anniversaries(today):
        found = [m for m in search(day) if parse_sender(m.sender)[1].lower() != me]
        if chosen := _pick_past(found, everyone):
            return label, [
                _story(Thread(m.thread_key, [m]), _past_why(m, everyone), folder.role, folder.name)
                for m in chosen
            ]
    return "", []


def _past_why(message: Summary, everyone: dict[str, Person]) -> str:
    person = everyone.get(parse_sender(message.sender)[1].lower())
    if person and person.sent:
        return "From someone you write with"
    return "A newsletter from back then" if message.bulk else "It came on this day"


def past_from_records(
    records: list[Record], today: date, everyone: dict[str, Person], roles: dict[str, str],
) -> tuple[str, list[Story]]:
    by_day: dict[date, list[Record]] = {}
    for record in records:
        if not record.sent:
            by_day.setdefault(datetime.fromtimestamp(record.when).date(), []).append(record)
    for label, day in anniversaries(today):
        found = [r for r in by_day.get(day, []) if r.folder in roles]
        if not found:
            continue
        messages = {
            r.uid: (r, Summary(
                r.uid, f"{r.name} <{r.address}>" if r.name else r.address, "", r.subject,
                datetime.fromtimestamp(r.when), r.thread, r.unread, bulk=r.bulk,
            )) for r in found
        }
        return label, [
            _story(Thread(m.thread_key, [m]), _past_why(m, everyone), roles[messages[m.uid][0].folder],
                   messages[m.uid][0].folder)
            for m in _pick_past([m for _, m in messages.values()], everyone)
        ]
    return "", []


# --- printing ---


NOISE = re.compile(
    r"view (?:this|it|in|online|email)|in your browser|web version|unsubscribe|trouble (?:viewing|reading)"
    r"|^\W*$|^https?://|©|all rights reserved", re.I,
)
GREETING = re.compile(r"(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\b.{0,30}[,!:]", re.I)


def excerpt(body: str, limit: int) -> str:
    """The start of what was written, without quotes, links and boilerplate."""
    lines = []
    for line in body.split("\n"):
        line = re.sub(r"\(?https?://\S+\)?", "", line).strip()
        if line.startswith(">") or re.match(r"On .+ wrote:$|-+ ?(?:original|forwarded) message", line, re.I):
            break
        if line == "--":
            break
        if line and not NOISE.search(line) and (lines or not GREETING.fullmatch(line)):
            lines.append(line)
        if sum(map(len, lines)) > limit:
            break
    text = re.sub(r"\s*[─━═_*=~-]{4,}\s*", " ", " ".join(lines)).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


def _read(client: MailClient, story: Story, limit: int) -> None:
    try:
        emails, _ = client.read_thread(story.folder, story.uids[:1], "")
        story.text = excerpt(emails[0].body, limit)
    except Exception:
        pass  # the headline is enough


def build(client: MailClient, now: float | None = None, progress: Callable[[str], None] = lambda _: None) -> Edition:
    """Make today's edition. Nothing is marked as read by this."""
    now = now or time.time()
    account = client.account
    previous, scan = load(account.email), insights.load(account.email)
    today = datetime.fromtimestamp(now).date()

    progress("Collecting the morning mail…")
    inbox, sent = client.folder("inbox"), client.folder("sent")
    messages, more = client.list_messages(inbox.name, INBOX_LIMIT)
    written = client.list_messages(sent.name, SENT_LIMIT)[0] if sent else []
    records = merge(scan, [
        *(Record.from_summary(m, inbox.name, False) for m in messages),
        *(Record.from_summary(m, sent.name, True) for m in written),
    ])
    everyone = people.collect(records, people.load_notes(account.email))
    hidden = snoozed_now(account.email)
    threads = [t for t in group_threads(messages) if lasting_key(t) not in hidden]

    progress("Choosing the lead story…")
    waiting = needs_you(threads, account.email, everyone, records, now)
    for story in waiting:
        story.folder = inbox.name
    briefs = in_brief(threads, records, now)
    for story in briefs:
        story.folder = inbox.name
    edition = Edition(
        today.isoformat(), next_number(previous, now), int(now), waiting[0] if waiting else None,
        waiting[1:], briefs, figures(threads, records, len(waiting), more, now),
        forecast=forecast(records, now), scanned=scan is not None,
    )

    progress("Looking through the archive…")
    try:
        edition.past_title, edition.past = past_from_server(client, today, everyone)
    except Exception:
        roles = {f.name: f.role for f in client.folders() if f.role}
        edition.past_title, edition.past = past_from_records(records, today, everyone, roles)

    progress("Setting the type…")
    if edition.lead:
        _read(client, edition.lead, 700)
    for story in edition.waiting[:3]:
        _read(client, story, 110)
    for story in briefs:
        _read(client, story, 170)
    if not getattr(client, "offline", False):  # made from saved mail, so try again next time
        save(account.email, edition)
    return edition
