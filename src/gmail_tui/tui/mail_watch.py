"""Looks for new mail in the accounts that aren't on screen."""

import asyncio
import time

from gmail_tui import accounts
from gmail_tui.accounts import Account
from gmail_tui.models import display_name
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unified import AllInboxes

TICK = 20
GENTLE = 300  # seconds between checks, unless the inbox itself is checked less often


def _validity(client, folder: str) -> str:
    read = getattr(client, "validity", None)
    return read(folder) if read else ""


class MailWatch:
    def __init__(self, app) -> None:
        self.app = app
        self.newest: dict[str, tuple[str, int]] = {}  # the last UID known, by account
        self.unread: dict[str, int] = {}
        self.checked = -float("inf")
        self.working: set[str] = set()

    def start(self) -> None:
        self.app.set_interval(TICK, self.tick)

    def tick(self) -> None:
        seconds = self.app.cfg["inbox"]["refresh_seconds"]
        if not (seconds and self.app.several):
            return
        if time.monotonic() - self.checked >= max(GENTLE, seconds):
            self.checked = time.monotonic()
            self.app.run_worker(self.check(), group="mail-watch")

    def _on_screen(self) -> set[str]:
        """Accounts whose own screen already looks for new mail."""
        found = {self.app.account.email} if self.app.account else set()
        for screen in self.app.screen_stack:
            if isinstance(client := getattr(screen, "client", None), AllInboxes):
                found |= {c.account.email for c in client.members}
        return found

    async def check(self) -> None:
        shown = self._on_screen() | self.working
        await asyncio.gather(*(
            self._check(a) for a in accounts.load_accounts() if a.email not in shown
        ))

    def saw(self, client, folder, messages: list) -> None:
        """Mail that's been on screen isn't new any more."""
        if folder.role != "inbox":
            return
        if not isinstance(client, AllInboxes):
            self._note(client.account.email, _validity(client, folder.name), [m.uid for m in messages])
            return
        for slot, member in enumerate(client.members):
            if name := client.names.get(slot):
                uids = [client.own_uid(m) for m in messages if client.slot(m.uid) == slot]
                self._note(member.account.email, _validity(member, name), uids)

    def _note(self, email: str, validity: str, uids: list[int]) -> None:
        before = self.newest.get(email)
        known = before[1] if before and before[0] == validity else 0
        self.newest[email] = validity, max(uids, default=0) if not known else max(known, *uids, 0)

    async def _check(self, account: Account) -> None:
        email = account.email
        self.working.add(email)
        try:
            client = self.app.client_for(account)
            folder = await in_thread(client.folder, "inbox")
            page = self.app.cfg["inbox"]["max_results"]
            found, _ = await in_thread(client.list_messages, folder.name, page)
            if getattr(client, "offline", False):
                return
            self.unread[email] = await in_thread(client.unread_count, folder.name)
        except Exception:
            return  # opening the account will show what's wrong
        finally:
            self.working.discard(email)
        validity, before = _validity(client, folder.name), self.newest.get(email)
        self._note(email, validity, [m.uid for m in found])
        if before is None or before[0] != validity or email in self._on_screen():
            return
        new = sorted((m for m in found if m.unread and m.uid > before[1]), key=lambda m: m.uid)
        if new:
            self.app.notify(
                display_name(new[-1].sender) if len(new) == 1 else f"{len(new)} messages",
                title=f"New mail in {email}", markup=False,
            )
