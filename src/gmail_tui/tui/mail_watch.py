"""Notices new mail in every account, on whatever screen the app is."""

import asyncio
import time
from datetime import datetime, timedelta

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, Label, Select, Static

from gmail_tui import accounts, desktop
from gmail_tui.accounts import Account
from gmail_tui.models import Summary, display_name
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unified import AllInboxes

BATCH = 4  # seconds to wait for more mail before saying anything
PAGE = 20
GENTLE = 300  # seconds between looks at the other accounts, or more if the inbox is checked less often


def _validity(client, folder: str) -> str:
    read = getattr(client, "validity", None)
    return read(folder) if read else ""


class MailWatch:
    """The mail screens tell it what they load. It looks for itself at what isn't on screen."""

    def __init__(self, app) -> None:
        self.app = app
        self.newest: dict[str, tuple[str, int]] = {}  # the highest UID seen, by account
        self.unread: dict[str, int] = {}
        self.waiting: list[Summary] = []
        self.looked = datetime.min  # at the active account
        self.looked_around = -float("inf")  # at the others
        self.busy = False
        self.can_tell_focus = False  # some terminals never say

    def start(self) -> None:
        self.app.watch(self.app, "app_focus", self._focus_changed, init=False)
        self.app.set_interval(5, self.tick)

    def _focus_changed(self, focused: bool) -> None:
        self.can_tell_focus = True

    @property
    def level(self) -> str:
        return self.app.cfg["notifications"]["desktop"]

    @property
    def active(self) -> bool:
        return self.level in ("sender", "subject")

    # --- comparing ---

    def look(self, email: str, inbox: list[Summary], validity: str = "") -> list[Summary]:
        """Compare the inbox with last time. The first look only remembers it.

        Returns the new mail. It's also what a desktop notification will be about.
        """
        before = self.newest.get(email)
        # A rebuilt folder numbers its mail from the start again.
        known = before[1] if before and before[0] == validity else None
        self.newest[email] = validity, max([known or 0, *(m.uid for m in inbox)])
        if self.app.account and email == self.app.account.email:
            self.looked = datetime.now()
        if known is None:
            return []
        recent = datetime.now() - timedelta(days=1)  # undoing an archive gives old mail a new UID
        new = [m for m in inbox if m.unread and m.uid > known and m.date > recent]
        if new and self.active:
            if not self.waiting:
                self.app.set_timer(BATCH, self.flush)
            self.waiting += new
        return new

    def saw(self, client, folder, inbox: list[Summary]) -> None:
        """Look at what a mail screen has loaded, account by account."""
        if not isinstance(client, AllInboxes):
            self.look(client.account.email, inbox, _validity(client, folder.name))
            return
        for member, name, own in client.answers(inbox):
            self.look(member.account.email, own, _validity(member, name))

    def flush(self) -> None:
        messages, self.waiting = self.waiting, []
        watching = self.can_tell_focus and self.app.app_focus
        quiet = desktop.is_quiet(self.app.cfg["notifications"]["quiet_hours"], datetime.now())
        if messages and self.active and not (watching or quiet):
            self.app.run_worker(in_thread(desktop.send, *desktop.compose(messages, self.level)))

    # --- checking ---

    def tick(self) -> None:
        """Check the inboxes that no mail screen is checking already."""
        seconds = self.app.cfg["inbox"]["refresh_seconds"]
        if not seconds or self.app.pending:
            return
        if self.app.several and time.monotonic() - self.looked_around >= max(GENTLE, seconds):
            self.looked_around = time.monotonic()
            self.app.run_worker(self.check_others(), group="other-mail", exclusive=True)
        client = self.app.client
        if not (self.active and client) or self.busy:
            return
        if (datetime.now() - self.looked).total_seconds() < max(30, seconds) + 5:
            return
        self.app.run_worker(self._check(client), group="mail-watch", exclusive=True)

    async def _check(self, client) -> None:
        self.busy = True
        self.looked = datetime.now()
        try:
            if inbox := await in_thread(client.folder, "inbox"):
                found, _ = await in_thread(client.list_messages, inbox.name, PAGE)
                self.look(client.account.email, found, _validity(client, inbox.name))
        except Exception:
            pass  # opening the inbox will show what's wrong
        finally:
            self.busy = False

    def _elsewhere(self) -> list[Account]:
        """Accounts that are neither active nor part of a combined inbox on screen."""
        shown = {self.app.account.email} if self.app.account else set()
        for screen in self.app.screen_stack:
            if isinstance(client := getattr(screen, "client", None), AllInboxes):
                shown |= {c.account.email for c in client.members}
        return [a for a in accounts.load_accounts() if a.email not in shown]

    async def check_others(self) -> None:
        await asyncio.gather(*map(self._check_other, self._elsewhere()))

    async def _check_other(self, account: Account) -> None:
        email = account.email
        try:
            client = self.app.client_for(account)
            folder = await in_thread(client.folder, "inbox")
            # As many as a mail screen loads, because this also becomes the saved list.
            page = self.app.cfg["inbox"]["max_results"]
            found, _ = await in_thread(client.list_messages, folder.name, page)
            if getattr(client, "offline", False):
                return
            self.unread[email] = await in_thread(client.unread_count, folder.name)
        except Exception:
            return  # opening the account will show what's wrong
        if account not in self._elsewhere():
            return  # it was opened meanwhile, and that screen tells about its own mail
        if new := self.look(email, found, _validity(client, folder.name)):
            self.app.notify(
                display_name(new[0].sender) if len(new) == 1 else f"{len(new)} messages",
                title=f"New mail in {email}", markup=False,
            )


class NotificationSettings(Vertical):
    DEFAULT_CSS = """
    NotificationSettings { height: auto; }
    NotificationSettings .hint { width: 1fr; padding: 1; color: $text-muted; }
    NotificationSettings #quiet_hours { width: 20; }
    """

    def __init__(self, options: dict) -> None:
        super().__init__()
        self.options = options

    def compose(self) -> ComposeResult:
        level = self.options["desktop"]
        yield Static("Desktop notifications", classes="section")
        with Horizontal(classes="field"):
            yield Label("When mail arrives")
            yield Select(
                desktop.LEVELS, value=level if level in dict(map(reversed, desktop.LEVELS)) else "off",
                allow_blank=False, id="desktop", disabled=not desktop.available(),
            )
        with Horizontal(classes="field"):
            yield Label("Quiet hours")
            yield Input(self.options["quiet_hours"], placeholder="22:00-07:00", id="quiet_hours")
            yield Static(
                "Leave empty for none." if desktop.available() else "Notifications need notify-send.",
                classes="hint",
            )

    def values(self) -> dict:
        return {
            "desktop": self.query_one("#desktop", Select).value,
            "quiet_hours": self.query_one("#quiet_hours", Input).value.strip(),
        }
