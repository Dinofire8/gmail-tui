"""An X-ray of a message: what is worth knowing before trusting it.

Nothing here can prove a message is safe, so nothing here says so.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from email.utils import parseaddr
from functools import lru_cache
from pathlib import PurePath

from gmail_tui import links as web
from gmail_tui.models import Email

NOTHING = "Nothing suspicious found"

# Names that scams borrow most, and the domains that really are theirs.
BRANDS = {
    "paypal": ("paypal.com", "paypal.me", "paypalobjects.com"),
    "amazon": ("amazon.com", "amazonaws.com", "amazonses.com", "amzn.to", "a.co", "aboutamazon.com"),
    "apple": ("apple.com", "icloud.com", "apple.news", "apple.co"),
    "microsoft": (
        "microsoft.com", "microsoftonline.com", "office.com", "office365.com", "live.com",
        "outlook.com", "windows.com", "aka.ms", "microsoft365.com", "sharepoint.com",
    ),
    "google": (
        "google.com", "gmail.com", "youtube.com", "goo.gl", "youtu.be", "googleapis.com",
        "withgoogle.com", "googlemail.com", "g.co",
    ),
    "netflix": ("netflix.com",),
    "facebook": ("facebook.com", "facebookmail.com", "fb.com", "fb.me", "meta.com", "metamail.com"),
    "instagram": ("instagram.com", "facebookmail.com"),
    "whatsapp": ("whatsapp.com", "wa.me"),
    "linkedin": ("linkedin.com", "lnkd.in"),
    "dropbox": ("dropbox.com", "dropboxmail.com"),
    "docusign": ("docusign.com", "docusign.net"),
    "coinbase": ("coinbase.com",),
    "binance": ("binance.com", "binance.us"),
    "venmo": ("venmo.com",),
    "ebay": ("ebay.com",),
    "walmart": ("walmart.com",),
    "costco": ("costco.com",),
    "spotify": ("spotify.com",),
    "yahoo": ("yahoo.com", "yahooinc.com", "yahoo-inc.com", "yahoo.net"),
    "chase": ("chase.com", "jpmorgan.com", "jpmchase.com"),
    "citibank": ("citi.com", "citibank.com", "citibankonline.com"),
    "bank of america": ("bankofamerica.com", "bofa.com"),
    "wells fargo": ("wellsfargo.com", "wellsfargoadvisors.com"),
    "capital one": ("capitalone.com",),
    "american express": ("americanexpress.com", "aexp.com", "amex.com"),
    "usps": ("usps.com", "usps.gov"),
    "fedex": ("fedex.com",),
    "dhl": ("dhl.com", "dhl.de"),
    "geek squad": ("bestbuy.com", "geeksquad.com"),
    "mcafee": ("mcafee.com",),
    "norton": ("norton.com", "nortonlifelock.com", "gendigital.com"),
    "irs": ("irs.gov",),
}
OFFICIAL = {
    "account", "accounts", "alert", "alerts", "billing", "care", "center", "centre", "com", "customer",
    "delivery", "department", "desk", "fraud", "help", "helpdesk", "id", "inc", "info", "invoice",
    "login", "mail", "member", "message", "no", "noreply", "notice", "notification", "notifications",
    "official", "online", "order", "orders", "payment", "payments", "prevention", "protection",
    "refund", "reply", "secure", "security", "service", "services", "shipping", "support", "system",
    "team", "tech", "the", "update", "updates", "verification", "verify", "wallet",
}
BAIT = {
    "account", "accounts", "alert", "billing", "confirm", "help", "id", "login", "pay", "payment", "recover",
    "recovery", "refund", "secure", "security", "service", "signin", "support", "unlock", "update",
    "verification", "verify", "wallet",
}
FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "aol.com",
    "icloud.com", "proton.me", "protonmail.com", "gmx.com", "gmx.net", "mail.com", "mail.ru",
    "yandex.com", "ymail.com", "zoho.com", "tutanota.com", "msn.com",
}

PROGRAMS = {
    "exe", "scr", "com", "pif", "bat", "cmd", "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta", "msi",
    "msix", "appx", "jar", "ps1", "lnk", "cpl", "dll", "reg", "apk", "chm", "scf", "url", "gadget",
}
DISKS = {"iso", "img", "vhd", "vhdx"}
MACROS = {"docm", "dotm", "xlsm", "xltm", "xlsb", "xlam", "pptm", "potm", "ppam"}
PAGES = {"html", "htm", "shtml", "xhtml", "mht", "mhtml", "svg"}
ARCHIVES = {"zip", "rar", "7z", "gz", "tar", "cab", "ace"}
DOCUMENTS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "jpg", "jpeg", "png", "csv"}

PRESSURE = re.compile(
    r"\b(?:within (?:the next )?(?:\d+|twenty.four|forty.eight) ?(?:hours?|hrs)|immediate(?:ly)? (?:action|attention|payment)"
    r"|act (?:now|immediately)|urgent(?:ly)?|as soon as possible|asap|final (?:notice|warning|reminder)"
    r"|right away|before (?:it is|it's) too late|(?:account|access|mailbox|service|profile|package|parcel)"
    r" (?:has been|have been|will be|was|is) (?:temporarily |permanently )?(?:suspended|limited|locked|closed|terminated"
    r"|deactivated|restricted|disabled|on hold|held|deleted)|unusual (?:activity|sign.?in)|legal action|arrest)\b",
    re.I,
)
ASK = re.compile(
    r"\b(?:(?:verify|confirm|validate|update) your (?:\w+ )?(?:account|identity|password|payment|billing|bank|card|details"
    r"|information|wallet)|wire (?:transfer|the)|bank transfer|(?:new|updated|changed) (?:bank|banking|payment) details"
    r"|(?:pay|send|transfer|buy|purchase|deposit)\b[^.\n]{0,60}\b(?:gift cards?|bitcoin|btc|crypto|usdt|ethereum)"
    r"|(?:seed|recovery) phrase|customs fee|(?:delivery|release|processing) fee|social security number"
    r"|(?:enter|provide|send|share|submit|re-?enter) your (?:\w+ )?password)\b", re.I,
)
SECRET = re.compile(
    r"\b(?:i (?:have |'ve )?(?:hacked (?:into )?your|recorded\b[^.\n]{0,60}\byour (?:web ?cam|camera)"
    r"|(?:installed|infected)\b[^.\n]{0,60}\b(?:malware|trojan|spyware|keylogger))"
    r"|scratch\b[^.\n]{0,40}\b(?:codes?|cards?)|gift cards?\b[^.\n]{0,80}\b(?:codes?|photos?|pictures?)\b[^.\n]{0,30}\b(?:send|back|me)"
    r"|(?:keep this|this is) (?:strictly )?(?:confidential|between us|a surprise)[^.\n]{0,80}gift cards?)\b", re.I,
)


@dataclass(frozen=True)
class Finding:
    title: str
    detail: str
    notable: bool = True


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    trackers: int = 0  # images that would have reported you reading this
    tracked_links: int = 0
    sites: list[tuple[str, int]] = field(default_factory=list)
    misleading: dict[str, str] = field(default_factory=dict)  # address to the site it really is

    @property
    def notable(self) -> list[Finding]:
        return [f for f in self.findings if f.notable]

    @property
    def verdict(self) -> str:
        found = self.notable
        if not found:
            return NOTHING
        more = f" and {len(found) - 1} more" if len(found) > 1 else ""
        return f"Worth a second look: {found[0].title[0].lower() + found[0].title[1:]}{more}"


# --- who sent it ---


@dataclass
class Checks:
    """What the receiving provider found when the message arrived."""

    by: str = ""
    results: dict[str, str] = field(default_factory=dict)

    @property
    def confirmed(self) -> bool:
        return self.results.get("dmarc") == "pass"


RECEIVERS = {"gmail": ("google.com",), "yahoo": ("yahoo.com", "yahoo.net", "aol.com")}


def read_checks(header: str, provider: str = "") -> Checks:
    """Parse Authentication-Results, if it was written by the account's own provider."""
    # Comments can hold anything, including text the sender chose.
    header = re.sub(r'"[\w+/=.-]*"', " ", header[:5000])
    while (shorter := re.sub(r"\([^()]*\)", " ", header)) != header:
        header = shorter
    if re.search(r'["()]', header):  # odd enough to be an attempt at faking a result
        return Checks()
    server, *results = header.split(";")
    by = server.split()[0].lower() if server.split() else ""
    trusted = RECEIVERS.get(provider) or [d for group in RECEIVERS.values() for d in group]
    if not web.under(by, trusted):
        return Checks()
    found: dict[str, str] = {}
    for result in results:
        match = re.match(r"\s*(dmarc|dkim|spf)\s*=\s*(\w+)", result, re.I)
        if match:
            name, value = match[1].lower(), match[2].lower().replace("success", "pass")
            if found.get(name) != "pass":  # one good signature out of several is enough
                found[name] = value
    return Checks(by, found)


def _sender_checks(checks: Checks, domain: str) -> list[Finding]:
    name = web.show_host("//" + domain) if domain else "the sender"
    if not checks.results:
        return [Finding(
            "No sender check to go by",
            "Your mail provider normally notes whether a message really came from the address it "
            "shows. This one has no such note, which is usual for mail you sent yourself.", False,
        )]
    dmarc, spf, dkim = (checks.results.get(k, "none") for k in ("dmarc", "spf", "dkim"))
    if dmarc == "pass":
        return [Finding(
            f"The address is real: {name}",
            f"Your provider confirmed this came from {name}. That says who sent it, not whether "
            "they are honest: anyone can register a domain.", False,
        )]
    if dmarc == "fail":
        return [Finding(
            "The sender's address may be forged",
            f"It claims to come from {name}, but your provider couldn't match it to that "
            "domain. Mailing lists and forwarding can cause this too. If it asks for anything, "
            "contact the sender another way.",
        )]
    if "pass" not in (spf, dkim):
        return [Finding(
            "Nothing confirms who sent this",
            f"Your provider found no working proof that this came from {name}. Small or old mail "
            "servers sometimes lack it, and so do forgeries.",
        )]
    return [Finding(
        "The sender is only partly confirmed",
        f"{name} doesn't publish a policy for spotting forgeries, so your provider could confirm "
        "the server that sent this, but not the address you see.", False,
    )]


# --- names and domains ---

CHEAP = {"tk", "ml", "ga", "cf", "gq", "cc", "ws", "pw", "su", "to", "me", "io", "co", "ly", "so"}
LETTERS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "һ": "h", "ӏ": "l", "в": "b", "к": "k", "м": "m", "н": "h", "т": "t", "г": "r",
    "α": "a", "ο": "o", "ν": "v", "ρ": "p", "τ": "t", "υ": "u", "ι": "i", "κ": "k", "ε": "e",
    "ı": "i", "ɡ": "g", "ł": "l", "ø": "o", "0": "o", "1": "l", "3": "e", "5": "s",
})


def _plain_letters(text: str) -> str:
    """Spell a word the way it looks."""
    return text.lower().translate(LETTERS).replace("rn", "m").replace("vv", "w")


def _mixed_scripts(word: str) -> bool:
    latin = any("a" <= c <= "z" for c in word.lower())
    foreign = any("\u0370" <= c <= "\u052f" for c in word)  # Greek and Cyrillic
    return latin and foreign


@lru_cache(4096)
def owner(domain: str) -> str:
    """The brand a domain belongs to, if it's one we know."""
    org = web.org_domain(domain)
    label = org.partition(".")[0]
    for brand, domains in BRANDS.items():
        # amazon.de and paypal.co.uk count, but paypal.xyz doesn't.
        suffix = org.partition(".")[2]
        national = re.fullmatch(r"(?:com?\.)?[a-z]{2}", suffix) and suffix not in CHEAP
        if web.under(domain, domains) or (label == brand.replace(" ", "") and national):
            return brand
    return ""


def same_site(a: str, b: str) -> bool:
    a, b = web.ascii_host(a), web.ascii_host(b)
    return web.org_domain(a) == web.org_domain(b) or bool(owner(a) and owner(a) == owner(b))


@lru_cache(4096)
def imitates(domain: str) -> str:
    """The brand a domain is dressed up as, or an empty string."""
    if owner(domain):
        return ""
    fancy = web.unicode_host(domain)
    org = web.org_domain(fancy)
    label = org.partition(".")[0]
    words = label.split("-")
    for brand, domains in BRANDS.items():
        name = brand.replace(" ", "")
        if any(f".{real}." in f".{fancy}" for real in domains if len(real) > 6):
            return brand  # paypal.com.example.net
        if len(name) < 5:
            continue
        if label != name and _plain_letters(label) in (name, _plain_letters(name)):
            return brand
        if len(name) >= 6 and label != name and _slip(label, name):
            return brand
        spelled = [_plain_letters(word) for word in words]
        if len(words) > 1 and name in spelled and BAIT & set(words):
            return brand
    return ""


def _slip(word: str, name: str) -> bool:
    """One doubled or swapped letter: paypall, payapl."""
    if len(word) == len(name) + 1:
        return any(word[i] == word[i - 1] and word[:i] + word[i + 1:] == name for i in range(1, len(word)))
    if len(word) == len(name):
        return any(
            word[:i] + word[i + 1] + word[i] + word[i + 2:] == name for i in range(len(word) - 1)
        )
    return False


def _name_checks(name: str, address: str) -> list[Finding]:
    domain = address.rpartition("@")[2].lower()
    if not name or not domain:
        return []
    shown = re.search(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", name)
    if shown and not same_site(shown[1], domain) and not re.search(r"\bvia\b", name, re.I):
        return [Finding(
            "The name shows a different address",
            f"The sender's name contains {shown[0]}, but the message is really from {address}. "
            "Many mail apps show only the name, which is what this relies on.",
        )]
    if any(_mixed_scripts(word) for word in name.split()):
        return [Finding(
            "The sender's name uses look-alike letters",
            f"“{name}” mixes alphabets within a word, so some letters only look like the ones you "
            f"expect. The address is {address}.",
        )]
    words = re.findall(r"[^\W_]+", name.lower())
    for brand in BRANDS:
        parts = brand.split()
        for i in range(len(words)):
            if words[i:i + len(parts)] != parts:
                continue
            rest = words[:i] + words[i + len(parts):]
            if brand in ("chase", "norton") and not rest:
                continue  # also people's names
            if set(rest) <= OFFICIAL and owner(domain) != brand and not (
                brand == "yahoo" and domain in FREE_MAIL
            ):
                return [Finding(
                    f"It calls itself {_title(brand)}, but isn't from there",
                    f"The name says “{name}”, while the address is {address}. "
                    f"{_title(brand)} normally writes from {BRANDS[brand][0]}.",
                )]
    return []


def _title(brand: str) -> str:
    special = {
        "paypal": "PayPal", "ebay": "eBay", "usps": "USPS", "dhl": "DHL", "irs": "the IRS",
        "fedex": "FedEx", "linkedin": "LinkedIn", "whatsapp": "WhatsApp", "docusign": "DocuSign",
        "mcafee": "McAfee", "bank of america": "Bank of America",
    }
    return special.get(brand, brand.title())


def _domain_checks(domain: str, where: str) -> list[Finding]:
    shown = web.show_host("//" + domain)
    if brand := imitates(domain):
        return [Finding(
            f"{where} imitates {_title(brand)}",
            f"{shown} is made to look like {_title(brand)}, whose real site is {BRANDS[brand][0]}.",
        )]
    fancy = web.unicode_host(domain)
    if any(_mixed_scripts(label) for label in fancy.split(".")):
        return [Finding(
            f"{where} uses look-alike letters",
            f"{shown} mixes alphabets within a word. That is a common way to copy a known name.",
        )]
    if fancy != web.ascii_host(domain):
        return [Finding(
            f"{where} has letters outside a–z",
            f"{shown} is normal for many languages. Just check it's the site you expect.", False,
        )]
    return []


# --- links ---

ENDINGS = (
    "com|net|org|edu|gov|mil|info|biz|io|app|dev|co|uk|us|ca|au|de|fr|nl|eu|es|it|ch|at|be|se|no"
    "|dk|ie|in|jp|br|mx|nz|me|tv|ai|xyz|shop|online|site"
)
ADDRESS = re.compile(rf"(?:https?://|www\.)\S+|(?:[\w-]+\.)+(?:{ENDINGS})(?:[/?#:]\S*)?", re.I)


def _named_host(label: str) -> str:
    """The site a link's text names, if the text is an address."""
    label = label[:300].strip().rstrip(".,…")
    if " " in label and (inner := re.search(r"(?:https?://|www\.)\S+", label, re.I)):
        label = inner[0]
    if not ADDRESS.fullmatch(label) or "@" in label:
        return ""
    name = web.host(label if "://" in label else "https://" + label)
    return name if "." in name else ""


def mismatch(label: str, url: str) -> str:
    """The site a link's text names when it leads somewhere else, or an empty string."""
    named = _named_host(label)
    return named if named and not same_site(named, web.host(web.destination(url))) else ""


def _private(name: str) -> bool:
    return bool(re.match(r"(127|10|192\.168|172\.(1[6-9]|2\d|3[01]))\.", name))


def _link_checks(
    email: Email, domain: str, checks: Checks, pushy: bool, misleading: dict[str, str]
) -> list[Finding]:
    findings: dict[str, Finding] = {}
    clicks = Counter(web.host(url) for _, url in dict.fromkeys(email.links))
    for label, url in email.links:
        real = web.destination(url)
        name = web.host(real)
        if not name:
            continue
        if "@" in re.split(r"[/?#]", real.partition("://")[2])[0]:
            findings.setdefault("userinfo", Finding(
                "A link hides its real site",
                f"One link starts with another name before an @ sign, but goes to {web.show_host(real)}.",
            ))
        if re.fullmatch(r"[\d.]+|.*:.*", name) and not _private(name):
            findings.setdefault("number", Finding(
                "A link goes to a bare number",
                f"One link leads to {name} instead of a named site. Real companies don't do that.",
            ))
        for finding in _domain_checks(name, "A link"):
            findings.setdefault(finding.title, finding)
        named = mismatch(label, url)
        if not named:
            continue
        # Mail services route links through themselves, so the text and the address differ
        # in honest newsletters too. That excuse doesn't stretch to a borrowed brand.
        tracked = web.is_click_tracker(url) or (email.bulk and clicks[web.host(url)] >= 3)
        if owner(named) and owner(named) != owner(domain):
            excused = tracked and email.bulk and checks.confirmed and not pushy
        else:
            excused = tracked or (
                checks.confirmed and (same_site(named, domain) or same_site(name, domain))
            )
        detail = f"The text says {named}, but the link goes to {web.show_host(real)}."
        if excused:
            findings.setdefault("tracked", Finding(
                "Some links go through a mail service",
                f"{detail} Newsletters do this to count clicks.", False,
            ))
        else:
            misleading[url] = web.show_host(real)
            findings.setdefault("mismatch", Finding(
                "A link doesn't go where it says", detail + " Type the address yourself instead.",
            ))
    return list(findings.values())


# --- content ---


def _file_checks(email: Email) -> list[Finding]:
    findings = []
    for item in email.attachments:
        suffixes = [s[1:].lower().strip() for s in PurePath(item.filename).suffixes]
        kind = suffixes[-1] if suffixes else ""
        name = f"“{item.filename}”"
        if kind in PROGRAMS or kind in DISKS:
            disguised = len(suffixes) > 1 and suffixes[-2] in DOCUMENTS
            findings.append(Finding(
                "An attachment pretends to be a document" if disguised else "An attachment can run programs",
                f"{name} is a {kind} file, which can take over a computer when opened. "
                "Don't open it unless you were expecting exactly this.",
            ))
        elif kind in MACROS:
            findings.append(Finding(
                "An attachment can contain macros",
                f"{name} is an Office file that may carry small programs. If Office offers to "
                "enable content, say no unless you trust the sender.",
            ))
        elif kind in PAGES and (kind != "svg" or b"<script" in item.data.lower()):
            findings.append(Finding(
                "An attachment is a web page",
                f"{name} opens in your browser and can show a fake sign-in form. Don't type a "
                "password into it.",
            ))
        elif kind in ARCHIVES:
            findings.append(Finding(
                "There is a compressed attachment",
                f"{name} can hold any kind of file. Look at what's inside before opening it.", False,
            ))
    return findings


def _wording_checks(email: Email, checks: Checks) -> list[Finding]:
    body = "\n".join(line for line in email.body[:50_000].split("\n") if not line.startswith(">"))
    text = " ".join(f"{email.subject}. {body}".split())
    secret, hurry, ask = SECRET.search(text), PRESSURE.search(text), ASK.search(text)
    ordinary = checks.confirmed and (email.bulk or bool(owner(_domain(email.sender))))
    if secret:
        return [Finding(
            "It reads like a known scam",
            f"“{secret[0]}” is typical of gift card and blackmail scams. Real companies, bosses "
            "and officials never ask for this.", not ordinary,
        )]
    if hurry and ask:
        return [Finding(
            "It rushes you to pay or confirm something",
            f"It says “{hurry[0]}” and “{ask[0]}”. Hurry is how scams stop people from checking. "
            "Go to the company's site yourself instead of using this message.", not ordinary,
        )]
    return []


def _domain(sender: str) -> str:
    return parseaddr(sender[:1000])[1].rpartition("@")[2].lower()


def _reply_checks(email: Email, domain: str, risky: bool) -> list[Finding]:
    reply = _domain(email.reply_to)
    if not reply or not domain or same_site(reply, domain):
        return []
    address = parseaddr(email.reply_to)[1]
    found = _domain_checks(reply, "The reply address")
    if any(f.notable for f in found):
        return found
    return [Finding(
        "Replies go to a different address",
        f"This is from {domain}, but your reply would go to {address}. Contact forms and "
        "newsletters do this too, so it matters most if the message asks for something.",
        risky,
    )]


def xray(email: Email, provider: str = "") -> Report:
    """Everything notable about a message, most important first."""
    name, address = parseaddr(email.sender[:1000])
    domain = address.rpartition("@")[2].lower()
    checks = read_checks(email.auth_results, provider)
    who = _name_checks(name, address)
    if domain:
        who += _domain_checks(domain, "The sender's domain")
    wording = _wording_checks(email, checks)
    sender = _sender_checks(checks, domain)
    risky = any(f.notable for f in (*who, *wording, *sender))
    misleading: dict[str, str] = {}
    findings = [
        *who, *_link_checks(email, domain, checks, bool(wording), misleading), *_file_checks(email), *wording,
        *_reply_checks(email, domain, risky), *sender,
    ]
    urls = list(dict.fromkeys(url for _, url in email.links))
    sites = Counter(web.show_host(web.destination(url)) for url in urls)
    return Report(
        sorted(findings, key=lambda f: not f.notable), len(email.pixels),
        sum(map(web.is_click_tracker, urls)), sites.most_common(), misleading,
    )
