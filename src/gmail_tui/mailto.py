"""Reading mailto: links. They come from web pages, so nothing in them is trusted."""

from dataclasses import dataclass, field
from urllib.parse import unquote

from gmail_tui.compose import Draft
from gmail_tui.plaintext import clean

SCHEME = "mailto:"
LONGEST = 100_000  # characters in a link
LINE = 2_000  # in an address or subject field
TOLD = {
    "bcc": "hidden recipients", "attach": "an attachment", "attachment": "an attachment",
    "attachments": "an attachment", "from": "another sender", "reply-to": "another reply address",
}


@dataclass
class Link:
    draft: Draft
    ignored: list[str] = field(default_factory=list)  # what the link asked for and won't get

    @property
    def note(self) -> str:
        """What to tell the user when the message opens."""
        text = "A link filled this in. Check it before you send it."
        if self.ignored:
            text += f" The link also asked for {' and '.join(self.ignored)}, which was left out."
        return text


def is_link(text: str) -> bool:
    return text[:len(SCHEME)].lower() == SCHEME


def parse(link: str) -> Link:
    """Raises ValueError with a readable message if it isn't a usable link."""
    if not is_link(link):
        raise ValueError("That isn't a mailto: link.")
    if len(link) > LONGEST:
        raise ValueError("That link is too long.")
    path, _, query = link[len(SCHEME):].partition("#")[0].partition("?")
    fields = {"to": [path], "cc": [], "subject": [], "body": []}
    ignored = []
    for item in query.replace("&amp;", "&").split("&"):
        name, _, value = item.partition("=")
        name = unquote(name).strip().lower()
        if name in fields:
            fields[name].append(value)
        elif name in TOLD and TOLD[name] not in ignored:
            ignored.append(TOLD[name])
    # A + stays a plus: addresses use it, and mailto links have no other way to write a space.
    lines = {name: [clean(unquote(v)).strip() for v in fields[name]] for name in ("to", "cc", "subject")}
    if any(len(v) > LINE for values in lines.values() for v in values):
        raise ValueError("That link has too many recipients or too long a subject.")
    return Link(
        Draft(
            to=", ".join(filter(None, lines["to"])),
            cc=", ".join(filter(None, lines["cc"])),
            subject=" ".join(filter(None, lines["subject"])),
            body="\n".join(clean(unquote(v), multiline=True) for v in fields["body"]).strip("\n"),
        ),
        ignored,
    )
