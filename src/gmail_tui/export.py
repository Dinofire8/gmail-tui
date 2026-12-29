"""Saving a message as a file other programs can open."""

import re

from gmail_tui.models import Attachment, Email
from gmail_tui.plaintext import find_urls

WRAP = {"bold": "**", "italic": "*", "strike": "~~"}


def file_name(email: Email, suffix: str) -> str:
    subject = re.sub(r"\s+", " ", email.subject).strip(" .")
    return f"{subject[:55].strip() or 'message'}{suffix}"  # short enough in any alphabet


def to_eml(email: Email) -> Attachment:
    """The message exactly as it arrived."""
    if not email.raw:
        raise OSError("The original message isn't available.")
    return Attachment(file_name(email, ".eml"), "message/rfc822", email.raw)


def _escape(text: str) -> str:
    text = re.sub(r"([\\`*_\[\]<])", r"\\\1", text)
    return re.sub(r"^( *)(#{1,6} |[-+] |\d+[.)] )", r"\1\\\2", text)


def _line(email: Email, start: int, end: int, marks: list) -> str:
    """One line of the body with its styles as Markdown."""
    line = email.body[start:end]
    prefix = re.match(r"(?:> ?)*\s*(?:• |\d{1,6}\. )?", line)[0]
    offset = start + len(prefix)
    inside = [m for m in marks if m.start < end and m.end > offset]
    urls = [
        (a + start, b + start, url) for a, b, url in find_urls(line)
        if not any(m.style == "link" and m.start <= a + start < m.end for m in inside)
    ]
    cuts = sorted({offset, end, *(max(offset, m.start) for m in inside), *(min(end, m.end) for m in inside),
                   *(u[0] for u in urls), *(u[1] for u in urls)})
    out = [prefix.replace("• ", "- ")]
    heading = next((m for m in inside if re.fullmatch(r"h[1-6]", m.style)), None)
    if heading:
        out.append("#" * int(heading.style[1]) + " ")
    link = None
    for a, b in zip(cuts, cuts[1:]):
        active = [m for m in inside if m.start <= a and m.end >= b]
        now = next((m for m in active if m.style == "link"), None)
        if link is not now:
            if link:
                out.append(f"](<{link.url}>)")
            if now:
                out.append("[")
            link = now
        if any(u[0] == a for u in urls):
            out.append(f"<{email.body[a:b]}>")
            continue
        piece = email.body[a:b]
        core = piece.strip()
        if any(m.style == "code" for m in active) and core:
            core = f"`{core}`" if "`" not in core else _escape(core)
        else:
            core = _escape(core)
            for style in dict.fromkeys(m.style for m in active):
                if style in WRAP and core and not heading:
                    core = WRAP[style] + core + WRAP[style]
        lead = piece[:len(piece) - len(piece.lstrip())]
        out.append(lead + core + piece[len(piece.rstrip()):] if piece.strip() else piece)
    if link:
        out.append(f"](<{link.url}>)")
    return "".join(out)


def to_markdown(email: Email) -> Attachment:
    head = [f"# {_escape(email.subject or '(no subject)')}", ""]
    for label, value in (("From", email.sender), ("To", email.to), ("Cc", email.cc), ("Date", email.date)):
        if value:
            head.append(f"- **{label}:** {_escape(value)}")
    if email.attachments:
        names = ", ".join(_escape(item.filename) for item in email.attachments)
        head.append(f"- **Attachments:** {names}")

    tables = [m for m in email.marks if m.style == "table"]
    marks = sorted((m for m in email.marks if m.style != "table"), key=lambda m: m.start)
    out, position, fenced = [], 0, False
    nearby, coming = [], 0  # styles that reach the current line
    for line in email.body.split("\n"):
        end = position + len(line)
        table = any(t.start < end and t.end > position for t in tables)
        if table != fenced:
            out.append("```")
            fenced = table
        while coming < len(marks) and marks[coming].start < end:
            nearby.append(marks[coming])
            coming += 1
        nearby = [m for m in nearby if m.end > position]
        out.append(line if table else _line(email, position, end, nearby))
        position = end + 1
    if fenced:
        out.append("```")
    body = []
    for i, line in enumerate(out):  # a single line break only counts with two spaces before it
        following = out[i + 1] if i + 1 < len(out) else ""
        body.append(line + "  " if line.strip(" >") and following.strip(" >") and "```" not in line else line)
    linked = [
        f"- {_escape(label or url)}: <{url}>" for label, url in email.links
        if any(m.url == url and any(t.start <= m.start < t.end for t in tables) for m in marks)
    ]
    text = "\n".join([*head, "", *body, *(["", "Links in the tables above:", "", *linked] if linked else []), ""])
    return Attachment(file_name(email, ".md"), "text/markdown", text.encode())
