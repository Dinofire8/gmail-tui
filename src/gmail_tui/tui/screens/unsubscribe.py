import asyncio
import webbrowser
from datetime import datetime

from gmail_tui import unsubscribe
from gmail_tui.compose import Draft, build_message
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unsubscribe import Method, UnsubscribeError

DEADLINE = 45  # seconds, for a server that answers very slowly


def day_of(when: int) -> str:
    then = datetime.fromtimestamp(when)
    return f"{then:%B} {then.day}"


def question(method: Method, who: str, address: str) -> str:
    if method.kind == "one-click":
        text = f"This sends a single request to:\n\n    {method.host}\n\nNo page opens."
    elif method.kind == "email":
        text = f"This sends an email from your address to:\n\n    {method.target}\n\nSubject: {method.subject}"
        if method.body:
            body = " ".join(method.body.split())
            text += f"\nMessage: {body[:300]}{'…' if len(body) > 300 else ''}"
    else:
        text = f"This opens a page in your browser, where you finish it yourself:\n\n    {method.host}"
        if not method.target.lower().startswith("https:"):
            text += "\n\nThe link isn't encrypted."
    if not unsubscribe.related(method.host, address):
        text += (
            f"\n\nThat isn't {address.rpartition('@')[2]}. Many senders use a mailing service, "
            "but only continue if you trust this mail."
        )
    return f"Unsubscribe from {who} ({address})?\n\n{text}"


ACTIONS = {"one-click": "Unsubscribe", "email": "Send email", "link": "Open page"}


async def carry_out(client, method: Method) -> str:
    """Do what was confirmed. Returns what to tell the user."""
    if method.kind == "one-click":
        async with asyncio.timeout(DEADLINE):
            await in_thread(unsubscribe.one_click, method)
        return "Unsubscribed. It can take a few days for the mail to stop."
    if method.kind == "email":
        draft = Draft(to=method.target, subject=method.subject, body=method.body)
        warning = await in_thread(client.send, build_message(client.account, draft))
        if warning:
            raise UnsubscribeError(warning)
        return "Asked to unsubscribe. It can take a few days for the mail to stop."
    if not await in_thread(webbrowser.open, method.target):
        raise UnsubscribeError("No browser could be opened.")
    return "Finish unsubscribing in your browser."


async def unsubscribe_from(
    app, who: str, address: str, folder: str, uid: int, header: str, spam: bool = False,
    client=None,
) -> bool:
    """Ask, then unsubscribe in the best way on offer. Call from a worker.

    `client` is the account that got the mail, the active one unless given.
    """
    found = unsubscribe.methods(header)
    client = client or app.client
    email = client.account.email
    if any(m.target.lower().startswith("https:") for m in found):
        try:
            post = await in_thread(client.header, folder, uid, "LIST-UNSUBSCRIBE-POST")
        except Exception as error:
            app.notify(str(error), severity="error", timeout=8, markup=False)
            return False
        found = unsubscribe.methods(header, post)
    if not found:
        app.notify("This mail doesn't offer a safe way to unsubscribe")
        return False
    history = await in_thread(unsubscribe.load_history, email)
    before = history.get(address.lower())
    failed = ""
    for method in found:
        text = question(method, who, address)
        if before:
            text = f"You already did this on {day_of(before['at'])}.\n\n{text}"
        if spam:
            text += "\n\nThis is in Spam. Answering spam tells the sender that your address works."
        if not await app.push_screen_wait(Confirm(failed + text, ACTIONS[method.kind])):
            return False
        app.pending += 1
        try:
            message = await carry_out(client, method)
        except Exception as error:
            reason = "It took too long to answer." if isinstance(error, TimeoutError) else str(error)
            failed = f"That didn't work: {reason}\n\nThere's another way.\n\n"
            continue
        finally:
            app.pending -= 1
        try:
            await in_thread(unsubscribe.remember, email, address, method)
        except OSError as error:
            message += f" This couldn't be noted down, though: {error}"
        app.notify(message, timeout=8, markup=False)
        return True
    app.notify(f"Not unsubscribed. {reason}", severity="error", timeout=10, markup=False)
    return False
