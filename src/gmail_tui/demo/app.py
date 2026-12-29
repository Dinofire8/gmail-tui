"""The app with a made-up mailbox. Only use it inside sandbox()."""

import time
from datetime import datetime, timedelta

from textual.screen import ModalScreen, Screen
from textual.widgets import Static

from gmail_tui import accounts, config, drafts
from gmail_tui.accounts import Account
from gmail_tui.calendar import events
from gmail_tui.calendar.book import Book
from gmail_tui.calendar.events import Event
from gmail_tui.compose import Draft
from gmail_tui.demo import letters
from gmail_tui.demo.client import DemoClient, Mailbox
from gmail_tui.demo.keepsakes import keepsakes
from gmail_tui.offline import CachedClient
from gmail_tui.tui.app import GmailApp

MAIN = Account("robin@example.com", "gmail", name="Robin Vale", signature="Robin")
SIDE = Account("robin@example.org", "yahoo", name="Robin Vale")


class DemoBadge(Static):
    """Says "Demo" in the corner of every screen."""

    DEFAULT_CSS = """
    DemoBadge {
        overlay: screen; position: absolute; offset: 100vw 0; constrain: inside inside;
        width: auto; height: 1; padding: 0 1;
        background: $warning; color: auto; text-style: bold;
    }
    """


def prepare() -> None:
    """Fill the temporary folder with accounts, settings, a draft and some events."""
    accounts.save_active(SIDE)
    accounts.save_active(MAIN)
    downloads = config.CONFIG_DIR / "Downloads"
    config.save_config({"inbox": {"refresh_seconds": 30}, "downloads": str(downloads)})
    with drafts.create() as held:
        held.save(drafts.Saved(
            MAIN.email,
            Draft(
                to="Pemberton <pemberton@lettings.example.net>", subject="The ceiling, part two",
                body="Dear Mr. Pemberton,\n\nThe humming has started taking requests. I'd like to",
            ),
            saved_at=time.time() - 5000,
        ))
    today = events.now().replace(minute=0, second=0, microsecond=0)

    def event(title: str, days: int, hour: int, hours: float = 1, **more) -> Event:
        start = (today + timedelta(days=days)).replace(hour=hour)
        return Event(title, start, start + timedelta(hours=hours), **more)

    book = Book()
    for item in (
        event("Dumplings with Tomasz", 0, 12, location="By the station"),
        event("Water the office cactus (Gary)", 1, 9, 0.5, rrule="FREQ=WEEKLY"),
        event("Dentist. Be brave", 2, 8),
        event("Duck Pond Committee", 5, 18, 2, location="Outdoors, unless it's nice"),
        event("Flight PX 204 to Lisbon", 12, 9, 2, location="Seat 14F"),
    ):
        book.add(item)


def make_mailbox(email: str) -> Mailbox:
    now = datetime.now().replace(microsecond=0)
    mail, coming = [], []
    if email == MAIN.email:
        mail, coming = letters.current(now) + keepsakes(now) + letters.history(now), letters.arrivals()
    elif email == SIDE.email:
        mail = letters.side_job(now)
    return Mailbox(email, mail, coming)


def clients() -> dict[str, DemoClient]:
    """The made-up accounts without the app, for an assistant to try."""
    prepare()
    return {a.email: DemoClient(a, make_mailbox(a.email)) for a in (MAIN, SIDE)}


class DemoApp(GmailApp):
    lasting = False
    is_demo = True

    def __init__(self, opened: list[str] | None = None) -> None:
        prepare()
        super().__init__()
        self.sub_title = "Demo"
        self.opened = opened if opened is not None else []
        self.told = 0
        self.mailboxes: dict[str, Mailbox] = {}

    def make_client(self, account: Account, secret: str | None = None) -> CachedClient:
        if account.email not in self.mailboxes:
            self.mailboxes[account.email] = make_mailbox(account.email)
        client = DemoClient(account, self.mailboxes[account.email])
        return CachedClient(client, self._mail_store(account), self.cfg["offline"]["fetch_ahead"])

    def on_mount(self) -> None:  # Textual also calls GmailApp.on_mount
        self.screen_change_signal.subscribe(self, self._mark)
        self.set_interval(0.5, self._look)
        self.set_timer(0.3, self._introduce)

    def _introduce(self) -> None:
        self.notify(
            "Everything here is made up, and nothing leaves this computer. "
            "Try answering June about the goose.", title="This is a demo", timeout=8,
        )

    def _mark(self, screen: Screen) -> None:
        if not isinstance(screen, ModalScreen):
            self.call_after_refresh(self._add_badge, screen)

    def _add_badge(self, screen: Screen) -> None:
        if screen.is_attached and not screen.query(DemoBadge):
            screen.mount(DemoBadge("DEMO"))

    def _look(self) -> None:
        """Say which pages would have been opened in the browser."""
        for url in self.opened[self.told:]:
            self.notify(f"The demo doesn't open pages. This would be {url}", timeout=6, markup=False)
        self.told = len(self.opened)
