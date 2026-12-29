"""Rules written as a sentence: understanding one, and writing one out.

Anything that isn't understood is an error. A rule must never do more than its
sentence says because a word was skipped.
"""

import re
from dataclasses import dataclass, field

from gmail_tui.autopilot import Rule
from gmail_tui.client import Folder

HOUR, DAY = 3600, 86400
UNITS = {"hour": HOUR, "day": DAY, "week": 7 * DAY, "month": 30 * DAY, "year": 365 * DAY}
NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "ten": 10,
}
EXAMPLE = "newsletters from *@example.com older than 7 days → archive"
NOT_TARGETS = ("inbox", "sent", "drafts")  # folders a rule can't move mail to

ARROW = re.compile(
    r"\s*(?:→|->|=>|⇒|,?\s*\bthen\b|,?\s*\b(?:should|must) be\b|,?\s*\bgets?\b)\s*", re.I
)
QUOTED = r'"([^"]*)"|“([^”]*)”|‘([^’]*)’'
AGE = r"(\d+|an?|one|two|three|four|five|six|seven|ten)\s+(hour|day|week|month|year)s?"
DOMAIN = r"[\w-]+(?:\.[\w-]+)+"
ADDRESS = re.compile(rf"(\*@\*\.{DOMAIN}|\*?@{DOMAIN}|[^\s@,;*<>\"]+@{DOMAIN}|{DOMAIN})(?=$|[\s,;])", re.I)
SKIP = re.compile(
    r"(?:[\s,;]+|(?:and|that|which|is|are|was|were|it's|mails?|messages?|e-?mails?|any|all|every"
    r"|everything|the|when|if|whose|with|has|have|my|anything|sent|i)(?=$|[\s,;]))", re.I
)
STOP = re.compile(
    r"\s*(?:$|[,;]|(?:and|or|from|to|older|more than|with|whose|that|which|is|are|unread|read|about"
    r"|subject|newsletters?|mailing lists?|list mail|when|if|after|in the subject|i|not|but|except"
    r"|unless|without)(?=$|[\s,;]))", re.I,
)
HAS = r"(?:contain(?:s|ing)?|includ(?:es?|ing)|has|having|with|matching)"


class NotUnderstood(ValueError):
    """Says what to change about the sentence."""


@dataclass
class Known:
    """What names in a sentence can refer to."""

    me: str = ""
    names: dict[str, list[str]] = field(default_factory=dict)  # lower case name to addresses
    folders: list[Folder] = field(default_factory=list)

    def address_of(self, name: str) -> str:
        wanted = " ".join(name.casefold().split())
        found = self.names.get(wanted) or self.names.get(wanted.removeprefix("my ")) or []
        if len(found) == 1:
            return found[0]
        if found:
            raise NotUnderstood(
                f"{len(found)} people are called “{name}”: {', '.join(found[:3])}. Use an address."
            )
        raise NotUnderstood(
            f"Who is “{name}”? Use an address, or give someone that nickname in People."
        )


def names_of(people: dict) -> dict[str, list[str]]:
    """Names to look up, from people.collect. Your own nicknames come before their names."""
    given: dict[str, list[str]] = {}
    own: dict[str, list[str]] = {}
    for person in people.values():
        for table, name in ((own, person.nickname), (given, person.name)):
            if name:
                table.setdefault(" ".join(name.casefold().split()), []).append(person.address)
    return given | own


# --- reading ---


class _Reader:
    def __init__(self, text: str, known: Known) -> None:
        self.text, self.pos, self.known = text, 0, known

    def take(self, pattern: str | re.Pattern) -> re.Match | None:
        if isinstance(pattern, str):
            pattern = re.compile(pattern, re.I)
        if match := pattern.match(self.text, self.pos):
            self.pos = match.end()
        return match

    def words(self) -> str:
        """A quoted text, or everything up to a word with a meaning of its own."""
        self.take(r"\s+")
        if match := self.take(QUOTED):
            return next(g for g in match.groups() if g is not None).strip()
        start = self.pos
        while self.pos < len(self.text) and not STOP.match(self.text, self.pos):
            self.take(r"\s*[^\s,;]+")
        return self.text[start:self.pos].strip()

    def several(self, one) -> list[str]:
        """One or more values with "or" or a comma in between."""
        found = [one()]
        while True:
            start = self.pos
            if not self.take(r"\s*(?:,\s*(?:or\s+)?|or\s+|(?<=\s)or\s+)"):
                return found
            if not self.peek_value():
                self.pos = start
                return found
            found.append(one())

    def peek_value(self) -> bool:
        return self.pos < len(self.text) and not STOP.match(self.text, self.pos)

    def address(self) -> str:
        self.take(r"\s*(?:anyone (?:at|from)|someone at|everyone at)\s+")
        self.take(r"\s+")
        if match := self.take(ADDRESS):
            value = match[1].lower()
            return value if value.startswith("*") or "@" in value[1:] else f"*@{value.lstrip('@')}"
        name = self.words()
        if not name:
            raise NotUnderstood("From whom? Use an address such as sam@example.com.")
        return self.known.address_of(name)

    def recipient(self) -> str:
        if self.known.me and self.take(r"\s*me(?=$|[\s,;])"):
            return self.known.me.lower()
        return self.address()

    def text_value(self) -> str:
        value = self.words()
        if not value:
            raise NotUnderstood("Which words? For example: subject contains “invoice”.")
        return value


def seconds(count: str, unit: str) -> int:
    number = NUMBERS.get(count.lower()) or int(count)
    if not number:
        raise NotUnderstood("Write the age as “7 days” or “2 weeks”.")
    return number * UNITS[unit.lower()]


def read_age(text: str) -> int:
    """“7 days” as seconds."""
    if not text.strip():
        return 0
    match = re.fullmatch(rf"\s*{AGE}\s*", text, re.I)
    if not match:
        raise NotUnderstood("Write the age as “7 days” or “2 weeks”.")
    return seconds(match[1], match[2])


def _conditions(text: str, rule: Rule, known: Known) -> None:
    reader = _Reader(text, known)

    def once(name: str, value) -> None:
        if getattr(rule, name) not in (None, 0, []):
            raise NotUnderstood("It says the same kind of thing twice. Use “or” between choices.")
        setattr(rule, name, value)

    while reader.pos < len(text):
        # The conditions that start with a word SKIP would drop go first.
        if reader.take(rf"(?:with|has|have)\s+(?=(?:{QUOTED}|[^\s,;]+)(?:\s+or\s+(?:{QUOTED}|[^\s,;]+))*"
                       r"\s+in (?:the )?subject)"):
            once("subject_has", reader.several(reader.text_value))
            reader.take(r"\s+in (?:the )?subject")
        elif reader.take(r"i (?:haven't|have not|didn't|never) (?:read|open(?:ed)?)(?=$|[\s,;])"):
            once("unread", True)
        elif reader.take(r"i(?:'ve| have)? (?:read|opened)(?=$|[\s,;])"):
            once("unread", False)
        elif reader.take(SKIP):
            continue
        elif reader.take(rf"(?:from|sender)\s+(?:name\s+)?{HAS}(?=\s)"):
            once("sender_has", reader.several(reader.text_value))
        elif reader.take(r"(?:from|by)(?=\s)"):
            once("senders", reader.several(reader.address))
        elif reader.take(rf"(?:to|recipient)\s+{HAS}(?=\s)"):
            once("recipient_has", reader.several(reader.text_value))
        elif reader.take(r"(?:addressed )?to(?=\s)"):
            once("recipients", reader.several(reader.recipient))
        elif reader.take(rf"(?:subject(?:\s+{HAS})?|about)(?=\s)"):
            once("subject_has", reader.several(reader.text_value))
        elif match := reader.take(rf"(?:older than|more than|after|over)\s+{AGE}(?:\s+old)?(?=$|[\s,;])"):
            once("older", seconds(match[1], match[2]))
        elif match := reader.take(rf"{AGE}\s+old(?=$|[\s,;])"):
            once("older", seconds(match[1], match[2]))
        elif reader.take(r"(?:not|no) (?:unread|new)(?=$|[\s,;])|(?:already )?(?:read|opened)(?=$|[\s,;])"):
            once("unread", False)
        elif reader.take(r"(?:unread|unopened|not (?:read|opened))(?=$|[\s,;])"):
            once("unread", True)
        elif reader.take(r"(?:personal|not (?:from )?(?:an? )?(?:newsletters?|mailing lists?|list mail|lists?))"
                         r"(?=$|[\s,;])"):
            once("lists", False)
        elif reader.take(r"(?:from (?:an? )?)?(?:newsletters?|mailing lists?|list mail|bulk mail|bulk)(?=$|[\s,;])"):
            once("lists", True)
        else:
            word = reader.take(r"[^\s,;]+")[0]
            if word.lower() == "or":
                raise NotUnderstood("“or” only works between senders or words. Make two rules instead.")
            if word.lower() in ("not", "but", "except", "unless", "without"):
                raise NotUnderstood(f"Exceptions like “{word}” can't be written yet.")
            raise NotUnderstood(f"I don't know what “{word}” means here.")


def _find_folder(name: str, known: Known) -> Folder:
    name = re.sub(r"^(?:the\s+)?(?:(?:folder|label)\s+)?", "", name.strip(), flags=re.I)
    name = name.strip("\"“”‘’' ")
    plain = re.sub(r"\s+(?:folder|label)$", "", name, flags=re.I)
    for wanted in (name, plain):
        for folder in known.folders:
            if folder.label.casefold() == wanted.casefold():
                return folder
    raise NotUnderstood(f"There's no folder called “{plain}”." if plain else "Move it to which folder?")


def _set_move(rule: Rule, move: str, folder: str = "", label: str = "") -> None:
    if rule.move and (rule.move, rule.folder) != (move, folder):
        raise NotUnderstood("It can only move mail to one place.")
    rule.move, rule.folder, rule.label = move, folder, label


def move_to(rule: Rule, folder: Folder) -> None:
    if folder.role in NOT_TARGETS:
        raise NotUnderstood(f"A rule can't move mail to {folder.label}.")
    if folder.role in ("archive", "trash"):
        _set_move(rule, folder.role)
    else:
        _set_move(rule, "folder", folder.name, folder.label)


IT = r"(?:\s+(?:it|them|those|these))?"
END = r"(?=$|[\s,&+;])"
ACTIONS = [
    (re.compile(rf"(?:mark(?:ed)?{IT}(?:\s+as)?\s+read){END}", re.I), "mark_read"),
    (re.compile(rf"(?:star(?:red)?|flag(?:ged)?){IT}{END}", re.I), "star"),
    (re.compile(rf"archived?{IT}{END}", re.I), "archive"),
    (re.compile(rf"(?:trash(?:ed)?|bin(?:ned)?|deleted?){IT}{END}", re.I), "trash"),
    (re.compile(rf"(?:moved?|send|put|filed?){IT}\s+(?:to|in|into|under)\s+(?:the\s+)?(?:trash|bin){END}", re.I),
     "trash"),
    (re.compile(rf"(?:moved?|send|put|filed?){IT}\s+(?:to|in|into|under)\s+(?:the\s+)?archive{END}", re.I),
     "archive"),
]
JOIN = re.compile(r"(?:\s*(?:,\s*and\b|,|&|\+|;|\band\b|\bthen\b)\s*)", re.I)
MOVE = re.compile(rf"(?:moved?|send|put|filed?){IT}\s+(?:to|in|into|under)\s+", re.I)


def _take_action(text: str, pos: int, rule: Rule, known: Known) -> int | None:
    """Apply the action at `pos`. Returns where it ends, or None if there isn't one."""
    for pattern, name in ACTIONS:
        if match := pattern.match(text, pos):
            if name in ("archive", "trash"):
                _set_move(rule, name)
            else:
                setattr(rule, name, True)
            return match.end()
    if match := MOVE.match(text, pos):
        rest = text[match.end():]
        # Folder names may hold "and" or a comma, so try the longest reading first.
        cuts = [len(rest), *(m.start() for m in reversed(list(JOIN.finditer(rest))))]
        for cut in cuts:
            try:
                folder = _find_folder(rest[:cut], known)
            except NotUnderstood:
                if cut == cuts[-1]:
                    raise
                continue
            move_to(rule, folder)
            return match.end() + cut
    return None


def _actions(text: str, rule: Rule, known: Known) -> None:
    text, pos = text.strip(), 0
    while pos < len(text):
        end = _take_action(text, pos, rule, known)
        if end is None:
            word = re.split(r"[\s,;]", text[pos:])[0]
            raise NotUnderstood(
                f"I can't “{word}”. Try star, mark read, archive, trash or move to a folder."
            )
        pos = end
        if pos < len(text):
            joined = JOIN.match(text, pos)
            if not joined:
                raise NotUnderstood(f"I don't know what “{text[pos:].strip()}” means here.")
            pos = joined.end()


def _actions_first(text: str, rule: Rule, known: Known) -> str | None:
    """“Archive newsletters from…”: apply what's in front and return the conditions."""
    if match := re.fullmatch(r"mark\s+(?!as\b|read\b)(.+?)\s+as\s+read(?:\s*(?:,|and)\s*(.+))?", text, re.I):
        rule.mark_read = True
        _actions(match[2] or "", rule, known)
        return match[1]
    if (match := re.fullmatch(r"(?:move|put|send|file)\s+(?!to\b|it\b|them\b)(.+)\s+(?:to|into)\s+(.+)", text, re.I)):
        move_to_text = f"move to {match[2]}"
        _actions(move_to_text, rule, known)
        return match[1]
    pos, found = 0, False
    while (end := _take_action(text, pos, rule, known)) is not None:
        found, pos = True, end
        joined = JOIN.match(text, pos)
        if not joined:
            break
        pos = joined.end()
    return text[pos:] if found else None


def read_rule(text: str, known: Known) -> Rule:
    """A rule from a sentence. Raises NotUnderstood with a hint if any part is unclear."""
    text, rule = " ".join(text.replace("’", "'").split()).rstrip("."), Rule()
    # Quoted words may hold an arrow or "then".
    hidden = re.sub(QUOTED, lambda m: "_" * len(m[0]), text)
    if arrow := ARROW.search(hidden):
        _actions(text[arrow.end():], rule, known)
        _conditions(text[:arrow.start()], rule, known)
    else:
        rest = _actions_first(text, rule, known)
        if rest is None:
            _conditions(text, rule, known)  # says what's wrong, if anything
        else:
            _conditions(rest, rule, known)
    if rule.problem:
        raise NotUnderstood(rule.problem)
    return rule


# --- writing ---


def age_text(age: int) -> str:
    for unit in ("week", "day", "hour"):
        size = UNITS[unit]
        if age % size == 0 and (unit != "week" or age // size > 1):
            count = age // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{max(1, round(age / HOUR))} hours"


def _quote(text: str) -> str:
    return f'"{text}"' if "“" in text or "”" in text else f"“{text}”"


def action_text(rule: Rule) -> str:
    parts = []
    if rule.mark_read:
        parts.append("mark read")
    if rule.star:
        parts.append("star")
    if rule.move == "folder":
        parts.append(f"move to {rule.label or rule.folder}")
    elif rule.move:
        parts.append("archive" if rule.move == "archive" else "move to Trash")
    return " and ".join(parts)


def condition_text(rule: Rule) -> str:
    words = []
    if rule.unread is not None:
        words.append("unread" if rule.unread else "read")
    words.append({True: "newsletters", False: "personal mail", None: "mail"}[rule.lists])
    for lead, values, quoted in (
        ("from", rule.senders, False), ("from containing", rule.sender_has, True),
        ("to", rule.recipients, False), ("to containing", rule.recipient_has, True),
        ("subject contains", rule.subject_has, True),
    ):
        if values:
            words.append(f"{lead} {' or '.join(_quote(v) if quoted else v for v in values)}")
    if rule.older:
        words.append(f"older than {age_text(rule.older)}")
    return " ".join(words)


def write_rule(rule: Rule) -> str:
    """The rule as a sentence that read_rule understands the same way."""
    return f"{condition_text(rule)} → {action_text(rule)}"


def past_tense(rule: Rule) -> str:
    """“archived”, for reporting what happened."""
    parts = []
    if rule.mark_read:
        parts.append("marked read")
    if rule.star:
        parts.append("starred")
    if rule.move:
        parts.append({
            "archive": "archived", "trash": "moved to Trash",
        }.get(rule.move, f"moved to {rule.label or rule.folder}"))
    return " and ".join(parts)


# --- for the form ---


def read_addresses(text: str, known: Known) -> list[str]:
    """Addresses, domains or names with commas in between."""
    reader = _Reader(" ".join(text.replace(";", ",").split()).strip(", "), known)
    if not reader.text:
        return []
    found = reader.several(reader.recipient)
    if rest := reader.text[reader.pos:].strip():
        raise NotUnderstood(f"I don't know what “{rest}” means here. Put a comma between addresses.")
    return found


def read_words(text: str) -> list[str]:
    return [word for part in text.split(",") if (word := part.strip().strip("\"“”").strip())]


def _any(words: list[str]) -> str:
    return " or ".join(words)


def _who(pattern: str) -> str:
    if pattern.startswith("*@*."):
        return f"anyone at a part of {pattern[4:]}, such as mail.{pattern[4:]}"
    return f"anyone at {pattern[2:]}" if pattern.startswith("*@") else pattern


def explain(rule: Rule) -> list[tuple[str, str]]:
    """The rule spelled out, a line for each condition and action."""
    lines = []
    if rule.senders:
        lines.append(f"it's from {_any([_who(p) for p in rule.senders])}")
    if rule.sender_has:
        lines.append(f"the sender's name or address contains {_any([_quote(w) for w in rule.sender_has])}")
    if rule.recipients:
        lines.append(f"it's addressed to {_any([_who(p) for p in rule.recipients])}")
    if rule.recipient_has:
        lines.append(f"a recipient contains {_any([_quote(w) for w in rule.recipient_has])}")
    if rule.subject_has:
        lines.append(f"the subject contains {_any([_quote(w) for w in rule.subject_has])}")
    if rule.lists is not None:
        lines.append("it's a newsletter or from a mailing list" if rule.lists
                     else "it isn't a newsletter or from a mailing list")
    if rule.unread is not None:
        lines.append("it's unread" if rule.unread else "it has been read")
    if rule.older:
        lines.append(f"it's been there for {age_text(rule.older)}")
    spelled = [("If" if not i else "and", line) for i, line in enumerate(lines)]
    actions = []
    if rule.mark_read:
        actions.append("mark it as read")
    if rule.star:
        actions.append("star it")
    if rule.move == "archive":
        actions.append("archive it, unless it's starred")
    elif rule.move == "trash":
        actions.append("move it to Trash, unless it's starred")
    elif rule.move:
        actions.append(f"move it to {rule.label or rule.folder}, unless it's starred")
    return spelled + [("then" if not i else "and", line) for i, line in enumerate(actions)]
