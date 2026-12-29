"""What a server says about the parts of a message."""

from email.message import Message

from gmail_tui.client import quote


def _text(value) -> str:
    return quote(value) if value else "NIL"


def _params(pairs) -> str:
    found = " ".join(f"{quote(k)} {quote(str(v))}" for k, v in pairs)
    return f"({found})" if found else "NIL"


def describe(part: Message) -> str:
    """A BODYSTRUCTURE, for the kinds of messages that the demo has."""
    if part.is_multipart():
        return "(" + "".join(map(describe, part.get_payload())) + f' "{part.get_content_subtype()}" NIL NIL NIL NIL)'
    main, sub = part.get_content_maintype(), part.get_content_subtype()
    params = [(k, v) for k, v in (part.get_params(failobj=[]) or [])[1:]]
    payload = str(part.get_payload())
    encoding = str(part.get("Content-Transfer-Encoding", "7bit"))
    lines = f" {payload.count(chr(10))}" if main == "text" else ""
    kind = part.get_content_disposition()
    name = part.get_filename()
    disposition = f"({_text(kind)} {_params([('filename', name)] if name else [])})" if kind else "NIL"
    return (
        f"({_text(main)} {_text(sub)} {_params(params)} NIL NIL {_text(encoding)} "
        f"{len(payload.encode('utf-8', 'surrogateescape'))}{lines} NIL {disposition} NIL NIL)"
    )
