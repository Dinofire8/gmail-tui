"""Notices new mail for desktop notifications, on whatever screen the app is."""

from datetime import datetime, timedelta

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, Label, Select, Static

from gmail_tui import desktop
from gmail_tui.models import Summary
from gmail_tui.tui.tasks import in_thread

BATCH = 4  # seconds to wait for more mail before saying anything
PAGE = 20


class MailWatch:
    def __init__(self, app) -> None:
        self.app = app
        self.newest: dict[str, int] = {}  # the highest UID seen, by account
        self.waiting: list[Summary] = []
        self.looked = datetime.min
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

    def look(self, email: str, inbox: list[Summary]) -> None:
        """Compare the inbox with last time. The first look only remembers it."""
        known = self.newest.get(email)
        self.newest[email] = max([known or 0, *(m.uid for m in inbox)])
        self.looked = datetime.now()
        if known is None or not self.active:
            return
        recent = datetime.now() - timedelta(days=1)  # undoing an archive gives old mail a new UID
        new = [m for m in inbox if m.unread and m.uid > known and m.date > recent]
        if not new:
            return
        if not self.waiting:
            self.app.set_timer(BATCH, self.flush)
        self.waiting += new

    def flush(self) -> None:
        messages, self.waiting = self.waiting, []
        watching = self.can_tell_focus and self.app.app_focus
        quiet = desktop.is_quiet(self.app.cfg["notifications"]["quiet_hours"], datetime.now())
        if messages and self.active and not (watching or quiet):
            self.app.run_worker(in_thread(desktop.send, *desktop.compose(messages, self.level)))

    def tick(self) -> None:
        """Check the inbox when no mail screen is doing that already."""
        seconds = self.app.cfg["inbox"]["refresh_seconds"]
        client = self.app.client
        if not (self.active and seconds and client) or self.busy or self.app.pending:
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
                self.look(client.account.email, found)
        except Exception:
            pass  # opening the inbox will show what's wrong
        finally:
            self.busy = False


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
