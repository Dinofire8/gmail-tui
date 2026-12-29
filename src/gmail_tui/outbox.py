"""Sending saved messages: once, at the right time, and never twice.

A message is marked as being sent before the server hears about it. If the app
dies there, or the connection breaks before the server answers, nobody can know
whether it went out, so it becomes "unsure" and waits for the user to decide.
"""

import time
from collections.abc import Callable
from dataclasses import replace
from email.message import EmailMessage
from email.utils import make_msgid

from gmail_tui.auth import AuthError
from gmail_tui.client import MailClient, MailError, MaybeSent
from gmail_tui.compose import build_message
from gmail_tui.drafts import DRAFT, Hold, Saved, hold, saved_messages

QUEUED = "queued"
SENDING = "sending"
FAILED = "failed"
UNSURE = "unsure"
PARTIAL = "partial"  # sent, but not to everyone
SENT = "sent"

WAITING = (QUEUED, FAILED, UNSURE, PARTIAL)
ATTENTION = (FAILED, UNSURE, PARTIAL)
LATE = 60  # seconds after which a due message was clearly held up

DIED = "The app closed while this was being sent."


def new_message_id(account: str) -> str:
    """Kept across retries, so a copy that did arrive can be recognized."""
    return make_msgid(domain=account.rpartition("@")[2])


def outbox() -> list[Saved]:
    """Messages waiting or needing attention, soonest first."""
    items = [s for s in saved_messages() if s.state not in (DRAFT, SENT)]
    return sorted(items, key=lambda s: (s.state not in ATTENTION, s.send_at))


def deliver(
    ident: str, client_for: Callable[[str], MailClient]
) -> tuple[Saved, EmailMessage | None] | None:
    """Send a message that is due. Returns None if it isn't ours to send any more."""
    held = hold(ident)
    if held is None:
        return None
    with held:
        try:
            saved = held.load()
        except OSError as error:
            return _fail_unread(held, f"An attachment can't be read: {error}")
        if saved is None or saved.state != QUEUED or saved.send_at > time.time():
            return None
        message = None
        try:
            client = client_for(saved.account)
            message = build_message(client.account, saved.draft, saved.message_id)
        except Exception as error:
            saved.state, saved.note = FAILED, str(error) or type(error).__name__
            held.save(saved)
            return saved, None

        saved.state, saved.note = SENDING, ""
        held.save(saved)  # if this fails, nothing is sent
        try:
            warning = client.send(message)
        except MaybeSent as error:
            saved.state, saved.note = UNSURE, str(error)
        except (MailError, AuthError) as error:
            saved.state, saved.note = FAILED, str(error)
        except Exception as error:
            saved.state, saved.note = UNSURE, str(error) or type(error).__name__
        else:
            saved.state, saved.note = (PARTIAL, warning) if warning else (SENT, "")
        try:
            held.save(saved)
        except OSError:
            pass  # stays marked as being sent, which is never retried
        else:
            if saved.state == SENT:
                _remove(held)
        return saved, message


def _remove(held: Hold) -> None:
    try:
        held.delete()
    except OSError:
        pass  # it's marked as sent, so all that's left is a file


def _fail_unread(held: Hold, note: str) -> tuple[Saved, None] | None:
    saved = _set(held.id, (QUEUED,), held, state=FAILED, note=note)
    return (saved, None) if saved else None


def _set(ident: str, states: tuple[str, ...], held: Hold, **fields) -> Saved | None:
    try:
        saved = held.load()
    except OSError:
        # Without its attachments it can't be saved whole, so only report it.
        found = next((s for s in saved_messages() if s.id == ident), None)
        if found and found.state in states:
            return replace(found, **fields)
        return None
    if saved is None or saved.state not in states:
        return None
    for name, value in fields.items():
        setattr(saved, name, value)
    held.save(saved)
    return saved


def change(ident: str, states: tuple[str, ...], **fields) -> Saved | None:
    """Update a message if it's free and still in one of these states."""
    held = hold(ident)
    if held is None:
        return None
    with held:
        return _set(ident, states, held, **fields)


def reopen(ident: str, states: tuple[str, ...]) -> tuple[Hold, Saved] | None:
    """Turn a message back into a draft and keep hold of it for editing."""
    held = hold(ident)
    if held is None:
        return None
    try:
        saved = held.load()
        if saved is None or saved.state not in states:
            held.release()
            return None
        if saved.state != DRAFT:
            saved.note = {
                UNSURE: "An earlier copy of this message may already have been sent.",
                PARTIAL: "Some of the recipients already got this message.",
            }.get(saved.state, "")
            saved.state, saved.send_at = DRAFT, 0
            held.save(saved)
    except BaseException:
        held.release()
        raise
    return held, saved


def recover() -> list[Saved]:
    """Find messages that an app which died was sending, and stop them being retried."""
    found = []
    for item in saved_messages():
        if item.state == SENDING:
            if saved := change(item.id, (SENDING,), state=UNSURE, note=DIED):
                found.append(saved)
        elif item.state == SENT and (held := hold(item.id)):
            with held:
                _remove(held)
    return found


def postpone_late(grace: float, late: float = LATE) -> list[tuple[Saved, float]]:
    """Give messages that came due while the app was closed or asleep a moment to
    be stopped. Returns them with the time they were meant to go."""
    now, found = time.time(), []
    for item in outbox():
        if item.state == QUEUED and now - item.send_at > late:
            if saved := change(item.id, (QUEUED,), send_at=now + grace):
                found.append((saved, item.send_at))
    return found
