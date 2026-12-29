"""Building new messages, replies and forwards."""

from dataclasses import dataclass, field, replace
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from markdown_it import MarkdownIt

from gmail_tui.accounts import Account
from gmail_tui.models import Attachment, Email, split_addresses

FORWARDED = "---------- Forwarded message ----------"


@dataclass
class Draft:
    to: str = ""
    cc: str = ""
    subject: str = ""
    body: str = ""
    in_reply_to: str = ""
    references: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    markdown: bool = False


def _join(addresses: list[tuple[str, str]]) -> str:
    # charset only affects encoding names, which we want to stay readable
    return ", ".join(
        f'"{name}" <{addr}>' if name and not name.replace(" ", "").isalnum()
        else f"{name} <{addr}>" if name else addr
        for name, addr in ((n.replace('"', ""), a) for n, a in addresses)
    )


def _prefixed(prefix: str, subject: str) -> str:
    return subject if subject.lower().startswith(prefix.lower()) else f"{prefix} {subject}"


def reply(email: Email, me: str, everyone: bool = False) -> Draft:
    mine = me.lower()
    from_me = any(a.lower() == mine for _, a in split_addresses(email.sender))
    # Replying to your own message continues the conversation with its recipients.
    to = split_addresses(email.to) if from_me else split_addresses(email.reply_to or email.sender)
    cc = []
    if everyone:
        seen = {mine, *(a.lower() for _, a in to)}
        for name, addr in split_addresses(*([] if from_me else [email.to]), email.cc):
            if addr.lower() not in seen:
                seen.add(addr.lower())
                cc.append((name, addr))
    quoted = "\n".join(f"> {line}".rstrip() for line in email.body.splitlines())
    when = f"On {email.date}, " if email.date else ""
    return Draft(
        to=_join(to),
        cc=_join(cc),
        subject=_prefixed("Re:", email.subject),
        body=f"\n\n{when}{email.sender} wrote:\n{quoted}\n",
        in_reply_to=email.message_id,
        references=f"{email.references} {email.message_id}".strip(),
    )


def forward(email: Email) -> Draft:
    return Draft(
        subject=_prefixed("Fwd:", email.subject),
        body=(
            f"\n\n{FORWARDED}\n"
            f"From: {email.sender}\nDate: {email.date}\n"
            f"Subject: {email.subject}\nTo: {email.to}\n\n{email.body}\n"
        ),
        attachments=list(email.attachments),
    )


def with_signature(draft: Draft, signature: str) -> Draft:
    """Put the signature where you type, above any quoted message."""
    if not signature.strip():
        return draft
    return replace(draft, body=f"\n\n-- \n{signature.strip()}\n{draft.body}")


def to_html(text: str) -> str:
    """Render Markdown. HTML in the text is escaped, never passed through."""
    markdown = MarkdownIt("commonmark", {"html": False, "breaks": True})
    markdown.enable(["table", "strikethrough"])
    markdown.disable("lheading")  # "-- " above a signature isn't a heading
    return f"<!DOCTYPE html>\n<html><body>\n{markdown.render(text)}</body></html>\n"


def build_message(account: Account, draft: Draft, message_id: str = "") -> EmailMessage:
    """Raises ValueError with a readable message if the draft can't be sent."""
    message = EmailMessage()
    message["From"] = formataddr((account.name, account.email)) if account.name else account.email
    recipients = 0
    for header, value in (("To", draft.to), ("Cc", draft.cc)):
        if not value.strip():
            continue
        addresses = split_addresses(value)
        bad = [a for _, a in addresses if not all(a.rpartition("@")[::2]) or " " in a]
        if bad or not addresses:
            raise ValueError(f"Check the {header} address: {bad[0] if bad else value}")
        message[header] = ", ".join(formataddr(a) for a in addresses)
        recipients += len(addresses)
    if not recipients:
        raise ValueError("Add at least one recipient.")
    message["Subject"] = draft.subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = message_id or make_msgid(domain=account.email.rpartition("@")[2])
    if draft.in_reply_to:
        message["In-Reply-To"] = draft.in_reply_to
        message["References"] = draft.references
    message.set_content(draft.body)
    if draft.markdown:
        message.add_alternative(to_html(draft.body), subtype="html")
    for item in draft.attachments:
        maintype, _, subtype = item.content_type.partition("/")
        if maintype in ("message", "multipart"):
            maintype, subtype = "application", "octet-stream"
        message.add_attachment(
            item.data, maintype=maintype, subtype=subtype or "octet-stream", filename=item.filename
        )
    return message
