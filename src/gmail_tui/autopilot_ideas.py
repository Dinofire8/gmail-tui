"""Rules worth suggesting, from habits in the mail history Insights keeps."""

import statistics
from collections import Counter
from dataclasses import dataclass

from gmail_tui import insights
from gmail_tui.autopilot import Rule, address_matches
from gmail_tui.insights import DAY, Scan
from gmail_tui.people import ROBOT

MOST = 12


@dataclass
class Idea:
    key: str  # remembered when it's turned down
    rule: Rule
    who: str
    why: str


def _covered(rules: list[Rule], address: str) -> bool:
    return any(address_matches(p, address) for r in rules for p in r.senders)


def ideas(scan: Scan | None, folders: dict[str, str], rules: list[Rule], dismissed: list[str]) -> list[Idea]:
    """Suggestions, the most useful first. `folders` maps folder names to their role."""
    if not scan:
        return []
    found: list[tuple[float, Idea]] = []
    yours, _ = insights.reply_times(scan.records)
    # All Mail doesn't say what was archived, so this only works without it.
    split = "all" not in {folders.get(r.folder) for r in scan.received}
    for sender in insights.by_sender(scan.received):
        address, count = sender.address, sender.count
        if _covered(rules, address):
            continue
        places = Counter(folders.get(r.folder, "") for r in sender.records)
        opened = count - sender.unread
        idea = None
        if sender.bulk and count >= 8 and sender.read_share < 0.1:
            idea = Idea(
                "ignored", Rule(senders=[address], lists=True, mark_read=True, move="archive"),
                sender.label, f"You opened {opened or 'none'} of the last {count:,}.",
            )
            score = 100 + count
        elif split and count >= 6 and places["archive"] >= 0.9 * count:
            idea = Idea(
                "archived", Rule(senders=[address], unread=False, older=DAY, move="archive"),
                sender.label, f"You archived {places['archive']:,} of the last {count:,}.",
            )
            score = 80 + count
        elif sender.bulk and split and places["inbox"] >= 8:
            idea = Idea(
                "piling", Rule(senders=[address], lists=True, unread=False, older=14 * DAY, move="archive"),
                sender.label, f"You read these, and {places['inbox']:,} are still in the inbox.",
            )
            score = 40 + places["inbox"]
        elif len(times := yours.get(address, [])) >= 4 and not ROBOT.search(address):
            usual = statistics.median(times)
            if usual <= 6 * 3600:
                idea = Idea(
                    "quick", Rule(senders=[address], star=True), sender.label,
                    f"You usually answer within {insights.duration(usual)}, "
                    f"{len(times)} times so far. A star keeps their mail in sight.",
                )
                score = 60 + len(times)
        if idea:
            idea.key = f"{idea.key}:{address}"
            if idea.key not in dismissed:
                found.append((score, idea))
    found.sort(key=lambda pair: -pair[0])
    return [idea for _, idea in found[:MOST]]
