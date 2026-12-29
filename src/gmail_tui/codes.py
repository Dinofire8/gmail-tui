"""Finding the sign-in code in a message, without mistaking a phone or order number for one."""

import re

from gmail_tui.models import Email

KIND = (
    r"(?:verification|verify|security|log[ -]?in|sign[ -]?in|sign[ -]?on|access|authentication|auth"
    r"|authorization|confirmation|identity|two[ -]factor|2fa|2-step|two-step|one[ -]time|single[ -]use"
    r"|activation|temporary|account)"
)
NAMED = (
    rf"(?:{KIND}(?: \w+)? (?:pass)?codes?|{KIND} pin|one[ -]time (?:password|pin)|passcode|\botp\b)"
)
STRONG = re.compile(NAMED, re.I)
PLAIN = re.compile(r"\b(?:your|this|the|following|enter|use|with) (?:\w+ )?code\b|\bcode(?: is|:)", re.I)
# Codes that open discounts and parcels, not accounts.
OTHER = re.compile(
    r"\b(?:promo|promotion(?:al)?|discount|coupon|voucher|gift|referral|invite|postal|post|zip|area"
    r"|country|dial(?:ing)?|qr|bar|source|error|sort|swift|tracking|booking|reservation|order|product"
    r"|dress|offer|redemption|status|exit)[ -]?code|\bcheckout\b|% off|\bconfirmation (?:number|code) for your"
    r" (?:order|booking|flight|trip|stay|reservation)", re.I,
)
SHAPE = (
    r"(?:[A-Z]-\d{6}|\d{3}[ -]\d{3}|\d{4}[ -]\d{4}|\d{4,8}"
    r"|(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])(?:[A-Z0-9]{5,8}|[A-Z0-9]{3,4}-[A-Z0-9]{3,4}))"
)
CODE = re.compile(rf"(?<![\w$€£¥#+./@(=-])(?<!\d[ )]){SHAPE}(?![\w%/@=+-]|[.,:]\d| ?[-(]?\d)")
NUMBERED = re.compile(
    r"(?:order|invoice|case|ticket|reference|ref|account|card|phone|call|tel|text|fax|ending(?: in)?|number"
    r"|no\.?|id|zip|box|suite|room|©|\(c\)|copyright)[ :#]*(?:is |at |us at )?$", re.I,
)
MEETING = re.compile(r"\bmeeting id\b|\bjoin (?:the |zoom |our )*(?:meeting|webinar|call)\b", re.I)
TRAVEL = re.compile(r"\b(?:itinerary|flight|reservation|booking|check-?in|boarding|guests?)\b", re.I)
YEAR = re.compile(r"(?:19|20)\d\d$")


def _codes(line: str, start: int, end: int) -> list[str]:
    """Codes that begin in this part of the line."""
    return [
        match[0] for match in CODE.finditer(line)
        if start <= match.start() < end
        and not NUMBERED.search(line[max(0, match.start() - 24):match.start()])
    ]


def _in_line(line: str, phrase: re.Pattern) -> str | None:
    """A code named and given on one line."""
    for match in phrase.finditer(line):
        after = _codes(line, match.end(), match.end() + 60)
        if after and not YEAR.match(after[0]):
            return after[0]
        # A year only counts when nothing but "is" or ":" separates it from the phrase.
        if after and re.match(rf"\s*(?:is|:)\s*:?\s*{re.escape(after[0])}", line[match.end():], re.I):
            return after[0]
        before = re.search(rf"({SHAPE}) (?:is|as) (?:your|the)\b[^.]{{0,40}}$", line[:match.end()])
        if before and _codes(line, before.start(1), before.end(1)):
            return before[1]
    return None


def find_code(email: Email) -> str | None:
    """The one-time code a message exists to deliver, or None."""
    lines = [line.strip(" *_\xa0") for line in email.body[:20_000].split("\n")]
    lines = [line for line in lines if line and not line.startswith(">")]
    lines = [email.subject, *lines]
    text = "\n".join(lines)
    if MEETING.search(text):
        return None
    travel = TRAVEL.search(text)
    trusted = any(STRONG.search(line[:500]) for line in lines)
    for number, line in enumerate(lines):
        line = line[:500]
        phrase = STRONG if STRONG.search(line) else PLAIN
        if not phrase.search(line) or OTHER.search(line):
            continue
        if travel and "confirmation" in line.lower():
            continue
        if code := _in_line(line, phrase):
            if trusted or (len(lines) < 25 and not re.search(r"[A-Z]", code)):
                return code
            continue
        if number == 0 or not trusted:
            continue
        for below in lines[number + 1:number + 4]:  # on a line of its own
            spaced = re.sub(r"(?<=^\w) (?=\w( |$))|(?<= \w) (?=\w( |$))", "", below)
            if CODE.fullmatch(spaced):
                return spaced
    return None


def bare(code: str) -> str:
    """What to paste: sites reject the space or dash that only helps reading."""
    if re.fullmatch(r"[\d -]+", code):
        return re.sub(r"\D", "", code)
    return code.removeprefix("G-") if re.fullmatch(r"G-\d{6}", code) else code
