"""Reading BODYSTRUCTURE: what a message holds, without downloading it."""

import re
from email.header import decode_header, make_header
from email.utils import collapse_rfc2231_value, decode_params, unquote

from gmail_tui.models import clean
from gmail_tui.shelf.files import MAX_DEPTH, MAX_PARTS, File, fallback_name

TOKEN = re.compile(
    rb'\s*(?:([()])|"((?:[^"\\]|\\.)*)"|\{(\d+)\+?\}\s*$|((?:[^\s()"\[]|\[[^\]]*\])+))', re.S
)


def _tokens(line: list) -> list:
    """The tokens of one or more FETCH answers. Text is bytes; brackets are str."""
    found = []
    for item in line:
        text, literal = item if isinstance(item, tuple) else (item, None)
        at = 0
        while text and (match := TOKEN.match(text, at)):
            at = match.end()
            bracket, quoted, size, atom = match.groups()
            if bracket:
                found.append(bracket.decode())
            elif quoted is not None:
                found.append(re.sub(rb"\\(.)", rb"\1", quoted, flags=re.S))
            elif atom is not None:
                found.append(None if atom.upper() == b"NIL" else atom)
        if literal is not None:
            found.append(literal)
    return found


def answers(data: list) -> list[tuple[int, dict[str, object]]]:
    """The sequence number and the attributes of each message in imaplib's FETCH output."""
    results: list[tuple[int, dict[str, object]]] = []
    stack: list[list] = []
    number = 0
    for token in _tokens([d for d in data if d]):
        if token == "(":
            stack.append([])
        elif token == ")":
            if not stack:
                continue
            done = stack.pop()
            if stack:
                stack[-1].append(done)
            else:
                pairs = zip(done[::2], done[1::2])
                results.append((number, {
                    k.decode("ascii", "replace").upper().partition("[")[0]: v
                    for k, v in pairs if isinstance(k, bytes)
                }))
        elif stack:
            stack[-1].append(token)
        elif isinstance(token, bytes) and token.isdigit():
            number = int(token)
    return results


def _text(value) -> str:
    if not isinstance(value, bytes):
        return ""
    try:
        return value.decode()
    except UnicodeDecodeError:
        return value.decode("latin-1")


def _params(value) -> dict[str, str]:
    """Names in lower case. Long or foreign values can be split and encoded (RFC 2231)."""
    if not isinstance(value, list):
        return {}
    pairs = [(_text(k).lower(), _text(v)) for k, v in zip(value[::2], value[1::2])]
    try:
        decoded = decode_params([("", ""), *pairs])[1:]
        # Only the values that weren't encoded come back without their quotes.
        return {k: unquote(collapse_rfc2231_value(v)) if isinstance(v, tuple) else collapse_rfc2231_value(v)
                for k, v in decoded}
    except (ValueError, TypeError, LookupError):
        return dict(pairs)


def _name(*candidates: str | None) -> str:
    for name in candidates:
        if name:
            if "=?" in name:
                try:
                    name = str(make_header(decode_header(name)))
                except (ValueError, LookupError):
                    pass
            if name := clean(name):
                return name
    return ""


def _disposition(part: list, at: int) -> tuple[str, dict[str, str]]:
    value = part[at] if len(part) > at else None
    if not isinstance(value, list) or not value:
        return "", {}
    return _text(value[0]).lower(), _params(value[1] if len(value) > 1 else None)


def _file(section: str, part: list) -> File | None:
    if len(part) < 7:
        return None
    main, sub, encoding = (_text(part[i]).lower() for i in (0, 1, 5))
    kind = f"{main}/{sub}"
    # Text and attached messages have extra fields before the disposition.
    place = 9 if main == "text" else 11 if kind == "message/rfc822" else 8
    disposition, params = _disposition(part, place)
    name = _name(params.get("filename"), _params(part[2]).get("name"))
    if not name and disposition != "attachment":
        return None
    octets = int(part[6]) if isinstance(part[6], bytes) and part[6].isdigit() else 0
    # Base64 has 57 bytes in each line of 78.
    size = round(octets * 57 / 78) if encoding == "base64" else octets
    return File(
        name or fallback_name(kind), kind, size, octets, section, encoding,
        inline=disposition != "attachment",
    )


def files_of(structure) -> list[File]:
    """The attachments that a parsed BODYSTRUCTURE mentions."""
    found: list[File] = []
    waiting = [("", structure, 0)]
    count = 0
    while waiting and count < MAX_PARTS:
        section, part, depth = waiting.pop()
        count += 1
        if not isinstance(part, list) or not part or depth > MAX_DEPTH:
            continue
        if isinstance(part[0], list):
            children = []
            for child in part:
                if not isinstance(child, list):
                    break
                children.append((f"{section}.{len(children) + 1}".lstrip("."), child, depth + 1))
            waiting += reversed(children)
        elif file := _file(section or "1", part):
            found.append(file)
    return found
