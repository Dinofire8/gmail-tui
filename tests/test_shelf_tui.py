import io
import threading
from datetime import datetime, timedelta

import pytest
from rich.console import Console
from textual.widgets import Button, Input, OptionList, Static

from gmail_tui import accounts, config
from gmail_tui.accounts import Account
from gmail_tui.client import MailError
from gmail_tui.demo.client import DemoClient, Mailbox
from gmail_tui.demo.letters import Letter, invitation, picture
from gmail_tui.offline import CachedClient
from gmail_tui.shelf.index import Shelf
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.all_inboxes import AllInboxesScreen
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.file_preview import FilePreview
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.invite import InviteCard
from gmail_tui.tui.screens.search import ResultScreen
from gmail_tui.tui.screens.shelf import ShelfScreen
from gmail_tui.tui.tasks import in_thread

ME, OTHER = "robin@example.com", "robin@example.org"
NOW = datetime.now().replace(microsecond=0)
ANN, BO = "Ann <ann@example.org>", '"Bo [x]" <bo@example.net>'


def letter(sender, subject, days, *files, **more):
    return Letter(sender, subject, "Hello", NOW - timedelta(days=days), files=list(files), **more)


def mail():
    meeting = invitation("one", "Planning", NOW + timedelta(days=3), 1, "Here", ANN)
    return [
        letter(ANN, "Pond", 1, ("pond.png", "image/png", picture())),
        letter(BO, "Pond again", 2, ("pond.png", "image/png", picture()), home=""),
        letter(BO, "Numbers", 3, ("n[b]umbers.csv", "text/csv", b"a,b\n1,2\n" * 500), starred=True),
        letter(ANN, "Meeting", 4, ("plan.ics", "text/calendar", meeting.encode())),
        letter(f"Robin <{ME}>", "Mine", 5, ("mine.txt", "text/plain", b"from me"), to=ANN, home="Sent"),
        letter(ANN, "Nothing here", 6),
    ]


class App(GmailApp):
    def __init__(self):
        super().__init__()
        self.boxes = {}

    def make_client(self, account, secret=None):
        letters = mail() if account.email == ME else [
            letter(ANN, "Other account", 1.5, ("other.txt", "text/plain", b"hi"), to=OTHER)
        ]
        box = self.boxes[account.email] = Mailbox(account.email, letters)
        return CachedClient(DemoClient(account, box), self._mail_store(account), False)


async def until(pilot, condition, tries=150):
    for _ in range(tries):
        if condition():
            return
        await pilot.pause(0.03)
    assert condition()


async def settle(pilot, turns=5):
    for _ in range(turns):
        await pilot.pause(0.03)


async def keys(pilot, *names):
    for name in names:
        await pilot.press(name)
        await settle(pilot, 3)


@pytest.fixture(autouse=True)
def quick(monkeypatch, tmp_path):
    monkeypatch.setattr("gmail_tui.shelf.index.PAUSE", 0)
    config.save_config({"downloads": str(tmp_path / "downloads")})


@pytest.fixture
async def home():
    accounts.save_active(Account(ME, "gmail"))
    app = App()
    async with app.run_test(size=(130, 42)) as pilot:
        await settle(pilot)
        yield pilot


async def look_everywhere(pilot):
    await keys(pilot, "m")
    assert isinstance(pilot.app.screen, Pick)
    await keys(pilot, "end", "enter")
    screen = pilot.app.screen
    await until(pilot, lambda: screen.stopped is None and not screen.reading and screen.coverage)
    return screen


@pytest.fixture
async def shelf(home):
    await keys(home, "H")
    await look_everywhere(home)
    yield home


def names(screen):
    return [p.top.file.name for p in screen.piles]


def text_of(widget):
    console = Console(file=io.StringIO(), width=100, record=True)
    console.print(widget.content)
    return console.export_text()


def detail(app):
    return text_of(app.screen.query_one("#detail", Static))


def told(app):
    return "\n".join(n.message for n in app._notifications)


def pick(screen, name):
    screen.rows.highlighted = names(screen).index(name)


async def test_starts_empty_and_says_how_far_it_looked(home):
    app = home.app
    await keys(home, "H")
    assert isinstance(app.screen, ShelfScreen)
    status = app.screen.query_one("#shelf-status", Static)
    await until(home, lambda: "Only saved mail so far" in str(status.content))
    screen = await look_everywhere(home)
    assert names(screen) == ["pond.png", "n[b]umbers.csv", "plan.ics"]
    assert "Looked at all 6 messages" in str(status.content)
    views = str(screen.query_one("#shelf-views", Static).content).replace("\u00a0", " ")
    assert "All 3" in views and "Pictures 1" in views and "From me 1" in views and "Archives" not in views
    # It's kept for the next time.
    await keys(home, "escape")
    assert isinstance(app.screen, HomeScreen)
    await keys(home, "H")
    await until(home, lambda: len(app.screen.piles) == 3)


async def test_rows_line_up(shelf):
    console = Console(file=io.StringIO(), width=60, record=True)
    console.print(shelf.app.screen._row(shelf.app.screen.piles[1]))
    first, second = console.export_text().splitlines()[:2]
    assert len(first.rstrip()) == len(second.rstrip()) and "n[b]umbers.csv" in first and "Bo [x]" in second


async def test_filter_sort_and_group(shelf):
    screen = shelf.app.screen
    await keys(shelf, "right")
    assert screen.view == "Pictures" and names(screen) == ["pond.png"]
    await keys(shelf, "left", "left")
    assert screen.view == "From me" and names(screen) == ["mine.txt"]
    await keys(shelf, "right", "b")
    assert screen.view == "All" and names(screen)[0] == "n[b]umbers.csv"
    await keys(shelf, "s")
    assert names(screen) == sorted(names(screen))
    await keys(shelf, "s", "g")
    assert names(screen).count("pond.png") == 2
    await keys(shelf, "slash", *"bo num")
    assert names(screen) == ["n[b]umbers.csv"]
    await keys(shelf, "enter")
    assert screen.focused is screen.rows
    await keys(shelf, "escape")
    assert len(screen.piles) == 4


async def test_details_show_a_preview(shelf):
    app, screen = shelf.app, shelf.app.screen
    await until(shelf, lambda: "▀" in detail(app))
    assert "Also from" in detail(app) and "weren't" in detail(app)
    pick(screen, "n[b]umbers.csv")
    await until(shelf, lambda: "first 200 rows" in detail(app))
    pick(screen, "plan.ics")
    await until(shelf, lambda: "Planning" in detail(app) and "at Here" in detail(app))


async def test_large_preview_saves_forwards_and_answers(shelf, tmp_path):
    app, screen = shelf.app, shelf.app.screen
    pick(screen, "plan.ics")
    await keys(shelf, "enter")
    assert isinstance(app.screen, FilePreview)
    await until(shelf, lambda: app.screen.shown)
    await keys(shelf, "I")
    assert isinstance(app.screen, InviteCard)
    await keys(shelf, "escape", "v")
    await until(shelf, lambda: (tmp_path / "downloads" / "plan.ics").exists())
    await keys(shelf, "f")
    await until(shelf, lambda: isinstance(app.screen, ComposeScreen))
    assert [a.filename for a in app.screen.attachments] == ["plan.ics"]
    assert not app.boxes[ME].inside("Sent")[1:]  # nothing was sent


async def test_saving_and_forwarding_several(shelf, tmp_path):
    app, screen = shelf.app, shelf.app.screen
    await keys(shelf, "space", "space")
    assert len(screen.marked) == 2
    await keys(shelf, "v")
    await until(shelf, lambda: "Saved 2 files" in told(app))
    assert (tmp_path / "downloads" / "pond.png").read_bytes() == picture()
    assert (tmp_path / "downloads" / "n[b]umbers.csv").exists() and not screen.marked
    screen.rows.highlighted = 0
    await keys(shelf, "space", "space", "f")
    await until(shelf, lambda: isinstance(app.screen, ComposeScreen))
    assert len(app.screen.attachments) == 2 and app.screen.draft.subject == "2 files"


async def test_opening_the_message(shelf):
    app = shelf.app
    await keys(shelf, "o")
    assert isinstance(app.screen, Pick)  # it came twice
    await keys(shelf, "down", "enter")
    await until(shelf, lambda: isinstance(app.screen, ResultScreen) and app.screen.emails)
    assert app.screen.emails[0].subject == "Pond again"
    await keys(shelf, "escape")
    assert isinstance(app.screen, ShelfScreen)


async def test_trash_asks_and_can_be_undone(shelf, monkeypatch):
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 30)
    app, screen, box = shelf.app, shelf.app.screen, shelf.app.boxes[ME]
    pick(screen, "n[b]umbers.csv")
    await keys(shelf, "d")
    assert isinstance(app.screen, Confirm)
    assert "1 starred message" in app.screen.question and "whole message" in app.screen.question
    await keys(shelf, "escape")
    assert len(screen.piles) == 3 and not app.pending
    await keys(shelf, "d")
    app.screen.query_one("#confirm", Button).press()
    await until(shelf, lambda: len(screen.piles) == 2)
    assert app.pending == 1 and not box.inside("Trash")
    await keys(shelf, "U")
    await until(shelf, lambda: len(screen.piles) == 3)
    assert not app.pending and not box.inside("Trash")


async def test_trashing_copies_keeps_the_newest(shelf):
    app, screen, box = shelf.app, shelf.app.screen, shelf.app.boxes[ME]
    await keys(shelf, "d")
    assert isinstance(app.screen, Choice) and "weren't compared" in app.screen.question
    app.screen.query_one("#older", Button).press()
    await until(shelf, lambda: box.inside("Trash") and not app.pending)
    assert [i.summary.subject for i in box.inside("Trash")] == ["Pond again"]
    await until(shelf, lambda: len(screen.piles[0].entries) == 1)
    assert names(screen)[0] == "pond.png"


async def test_failed_trash_comes_back(shelf, monkeypatch):
    app, screen = shelf.app, shelf.app.screen

    def fail(*args):
        raise MailError("no trash today")

    monkeypatch.setattr(app.client.inner, "move", fail)
    pick(screen, "plan.ics")
    await keys(shelf, "d")
    app.screen.query_one("#confirm", Button).press()
    await until(shelf, lambda: "no trash today" in told(app))
    await until(shelf, lambda: "plan.ics" in names(screen))


async def test_looking_can_be_stopped(home, monkeypatch):
    gate = threading.Event()
    app = home.app
    await keys(home, "H")
    screen = app.screen
    await until(home, lambda: not screen.reading)
    monkeypatch.setattr("gmail_tui.shelf.index.PAGE", 1)
    real, counted = Shelf._take, []

    def slow(*args):
        counted.append(1)
        if len(counted) > 1:
            gate.wait(5)
        return real(*args)

    monkeypatch.setattr(Shelf, "_take", staticmethod(slow))
    screen._look(100)
    await until(home, lambda: len(counted) > 1)
    assert "x stops" in str(screen.query_one("#shelf-status", Static).content)
    await keys(home, "x")
    gate.set()
    await until(home, lambda: screen.stopped is None)
    await until(home, lambda: "2 of" in screen.coverage)
    assert len(counted) == 2


async def test_problems_are_told(shelf, monkeypatch):
    app, screen = shelf.app, shelf.app.screen

    def fail(*args):
        raise MailError("no server [today]")

    monkeypatch.setattr(app.client.inner, "_run", fail)
    screen.previews.clear()
    for s in screen.shelves:
        s.fetched.clear()
    await keys(shelf, "ctrl+r")
    await until(shelf, lambda: "no server [today]" in told(app))
    await keys(shelf, "enter")
    view = app.screen.query_one("#file-text", Static)
    await until(shelf, lambda: "Couldn't get this file" in str(view.content))


async def test_from_an_open_message(home):
    app = home.app
    await keys(home, "1")
    await keys(home, "V")
    assert "No attachments" in told(app)
    await until(home, lambda: app.screen.threads)
    await keys(home, "enter")
    await until(home, lambda: app.screen.emails)
    await keys(home, "V")
    await until(home, lambda: isinstance(app.screen, FilePreview) and app.screen.shown)
    assert "▀" in text_of(app.screen.query_one("#file-text", Static))
    await keys(home, "o")
    assert isinstance(app.screen, FilePreview)  # it's open already
    await keys(home, "escape")
    assert type(app.screen) is MailScreen


async def trash_on_shelf(pilot, screen, *files):
    for name in files:
        pick(screen, name)
        await keys(pilot, "d")
        pilot.app.screen.query_one("#confirm", Button).press()
        await until(pilot, lambda: pilot.app.screen is screen and name not in names(screen))
    await keys(pilot, "escape")


@pytest.fixture
async def inbox(home):
    await keys(home, "1")
    screen = home.app.screen
    await until(home, lambda: len(screen.threads) == 4)
    return screen


def subjects(screen):
    return {t.latest.subject for t in screen.threads}


async def test_trash_from_the_mail_screens_shelf_reaches_the_list(home, inbox, monkeypatch):
    app = home.app
    await keys(home, "H")
    screen = await look_everywhere(home)
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 30)
    await trash_on_shelf(home, screen, "plan.ics", "n[b]umbers.csv")
    await until(home, lambda: app.screen is inbox)
    await until(home, lambda: subjects(inbox) == {"Pond", "Nothing here"})
    # Each undo brings back only its own message.
    await keys(home, "U")
    await until(home, lambda: subjects(inbox) == {"Pond", "Nothing here", "Numbers"} and app.pending == 1)
    await keys(home, "U")
    await until(home, lambda: len(inbox.threads) == 4 and not app.pending)


async def test_a_failed_trash_from_the_shelf_comes_back_to_the_list(home, inbox, monkeypatch):
    app = home.app
    await keys(home, "H")
    screen = await look_everywhere(home)
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 30)

    def fail(*args):
        raise MailError("no trash today")

    monkeypatch.setattr(app.client.inner, "move", fail)
    await trash_on_shelf(home, screen, "plan.ics")
    await until(home, lambda: len(inbox.threads) == 3)
    app.changes.flush()
    await until(home, lambda: len(inbox.threads) == 4 and not app.pending)


async def test_all_accounts_together():
    accounts.save_active(Account(OTHER, "gmail"))
    accounts.save_active(Account(ME, "gmail"))
    app = App()
    async with app.run_test(size=(130, 42)) as pilot:
        await settle(pilot)
        await keys(pilot, "0")
        assert isinstance(app.screen, AllInboxesScreen)
        await keys(pilot, "H")
        screen = await look_everywhere(pilot)
        assert names(screen) == ["pond.png", "other.txt", "n[b]umbers.csv", "plan.ics"]
        pick(screen, "other.txt")
        await until(pilot, lambda: "Account" in detail(app) and OTHER in detail(app))
        await keys(pilot, "d")
        app.screen.query_one("#confirm", Button).press()
        await until(pilot, lambda: app.boxes[OTHER].inside("Trash"))
        assert not app.boxes[ME].inside("Trash")


async def test_without_saved_mail(home):
    app = home.app
    app.cfg["offline"]["save_mail"] = False
    app.apply_offline()
    await keys(home, "H")
    screen = await look_everywhere(home)
    assert len(screen.piles) == 3
    assert isinstance(screen.query_one("#find"), Input) and isinstance(screen.rows, OptionList)
