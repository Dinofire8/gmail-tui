"""Working out where a link really goes, and opening it without the tracking."""

import re
from urllib.parse import unquote, urlsplit

from gmail_tui.plaintext import clean

# Only parameters that exist purely to follow people around. Anything unknown stays.
TRACKING = {
    "fbclid", "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "twclid",
    "ttclid", "li_fat_id", "mc_eid", "mc_cid", "igshid", "_hsenc", "_hsmi", "__hstc", "__hssc",
    "__hsfp", "hsctatracking", "vero_id", "vero_conv", "oly_anon_id", "oly_enc_id", "rb_clickid",
    "wickedid", "srsltid", "_openstat", "epik", "s_cid",
}
# A signature may cover the whole address, so these links are left exactly as they are.
SIGNED = re.compile(r"(^|[-_])(sig|sign|signed|signature|hmac|hash|checksum|digest)$", re.I)

CLICK_HOSTS = (
    "list-manage.com", "sendgrid.net", "awstrack.me", "mandrillapp.com", "hubspotlinks.com",
    "klclick.com", "klclick1.com", "klclick2.com", "klclick3.com", "rs6.net", "cmail19.com",
    "cmail20.com", "createsend1.com", "mailgun.org", "mjt.lu", "sparkpostmail.com", "exct.net",
    "ctrk.klclick.com", "convertkit-mail.com", "convertkit-mail2.com", "beehiiv.com",
    "mailerlite.com", "customeriomail.com", "sendibt2.com", "sendibt3.com", "hs-sites.com",
    "emltrk.com", "doubleclick.net", "urldefense.com", "urldefense.proofpoint.com",
    "safelinks.protection.outlook.com", "pstmrk.it", "acemlnb.com", "acemlna.com", "e2ma.net",
)
CLICK_PATH = re.compile(r"/(ls|wf|track|trk|e/c|c/e|ss)/(click|c|open)\b|/track(ing)?/click\b|/f/a/", re.I)
CLICK_LABEL = re.compile(r"(click\d*|links?\d*|track(ing)?|trk|clicks|go|url\d+|email|e|em\d*|lnks?)$", re.I)
SHORTENERS = {
    "bit.ly", "tinyurl.com", "ow.ly", "is.gd", "buff.ly", "rebrand.ly", "cutt.ly", "t.ly",
    "shorturl.at", "rb.gy", "tiny.cc", "s.id", "bl.ink", "t.co", "lnkd.in",
}
# Services that carry the real address inside their own.
WRAPPERS = (
    "safelinks.protection.outlook.com", "urldefense.com", "google.com", "facebook.com",
    "youtube.com", "slack-redir.net",
)

SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "ne", "or", "go", "gob", "nom", "sch"}
# Anyone can get a name under these, so the name is what counts.
SHARED = {
    "github.io", "gitlab.io", "web.app", "firebaseapp.com", "pages.dev", "workers.dev",
    "netlify.app", "vercel.app", "herokuapp.com", "blogspot.com", "wordpress.com", "weebly.com",
    "wixsite.com", "glitch.me", "azurewebsites.net", "cloudfront.net", "substack.com",
    "r2.dev", "onrender.com", "repl.co", "webflow.io", "myshopify.com", "duckdns.org", "ngrok.io",
}


def tidy(url: str) -> str:
    """One safe line, read the way a browser would read it."""
    url = clean(re.sub(r"[\t\r\n]", "", url)).strip().replace(" ", "%20")
    before, mark, query = url.partition("?")
    return before.replace("\\", "/") + mark + query


def host(url: str) -> str:
    try:
        return (urlsplit(url.replace("\\", "/")).hostname or "").rstrip(".").lower()
    except ValueError:
        return ""


def ascii_host(name: str) -> str:
    try:
        return name.encode("idna").decode()
    except UnicodeError:
        return name


def unicode_host(name: str) -> str:
    def decode(label: str) -> str:
        if not label.startswith("xn--"):
            return label
        try:
            return clean(label[4:].encode("ascii").decode("punycode"))
        except (UnicodeError, ValueError):
            return label

    return ".".join(decode(label) for label in name.lower().split("."))


def show_host(url: str) -> str:
    """The site a link goes to; both spellings if it isn't plain letters."""
    name = host(url)
    plain, fancy = ascii_host(name), unicode_host(name)
    return f"{fancy} ({plain})" if fancy != plain else name or "unknown site"


def org_domain(name: str) -> str:
    """The part someone had to register: mail.example.co.uk gives example.co.uk."""
    labels = name.lower().rstrip(".").split(".")
    if all(label.isdigit() for label in labels):
        return name
    keep = 2
    if len(labels) > 2 and (
        ".".join(labels[-2:]) in SHARED or (labels[-2] in SECOND_LEVEL and len(labels[-1]) == 2)
    ):
        keep = 3
    return ".".join(labels[-keep:])


def under(name: str, domains) -> bool:
    return any(name == d or name.endswith("." + d) for d in domains)


def destination(url: str) -> str:
    """Look inside well-known wrappers, such as Outlook's Safe Links, without visiting them."""
    if under(host(url), WRAPPERS):
        parts = url.split("/", 3)
        inner = re.search(r"https?://[^\s&]+", unquote(parts[3]) if len(parts) > 3 else "")
        if inner:
            return inner[0]
    return url


def is_click_tracker(url: str) -> bool:
    """Whether a link reports the click before sending you on."""
    name = host(url)
    path = "/" + "/".join(url.split("/", 3)[3:])
    if under(name, CLICK_HOSTS) or CLICK_PATH.search(path):
        return True
    # click.example.com/<long code> is how mail services brand their own trackers.
    first, _, rest = name.partition(".")
    return "." in rest and bool(CLICK_LABEL.match(first)) and len(path) > 40


def strip_tracking(url: str) -> tuple[str, list[str]]:
    """Drop known tracking parameters. Returns the address and the names removed."""
    before, mark, rest = url.partition("?")
    if not mark or "#" in before:
        return url, []
    query, hash_mark, fragment = rest.partition("#")
    kept, removed = [], []
    for item in query.split("&"):
        name = unquote(item.partition("=")[0]).lower()
        if SIGNED.search(name):
            return url, []
        (removed if name in TRACKING or name.startswith("utm_") else kept).append(item)
    if not removed:
        return url, []
    names = [unquote(item.partition("=")[0]) for item in removed]
    query = "&".join(kept)
    return before + (mark + query if query else "") + hash_mark + fragment, names
