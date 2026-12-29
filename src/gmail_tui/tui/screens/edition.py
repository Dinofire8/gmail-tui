import asyncio
import time
from datetime import datetime

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import Footer, Static

from gmail_tui import edition as press
from gmail_tui.edition import Edition, Figure, Story
from gmail_tui.insights import ago
from gmail_tui.models import Summary, Thread
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.tasks import in_thread

TITLE = """\
╔╦╗╦ ╦╔═╗  ╔╦╗╔═╗╦╦  ╦ ╦  ╔═╗╔╦╗╦╔╦╗╦╔═╗╔╗╔
 ║ ╠═╣║╣    ║║╠═╣║║  ╚╦╝  ║╣  ║║║ ║ ║║ ║║║║
 ╩ ╩ ╩╚═╝  ═╩╝╩ ╩╩╩═╝ ╩   ╚═╝═╩╝╩ ╩ ╩╚═╝╝╚╝"""
QUIET = "Nothing in the inbox seems to be waiting for you. Enjoy the quiet."
NO_BRIEFS = "No newsletters came in this week."
NO_PAST = "Nothing from this day in earlier mail."


class Masthead(Static):
    """The name of the paper, with the edition and date between rules."""

    DEFAULT_CSS = "Masthead { height: auto; padding: 0 1; }"

    def __init__(self) -> None:
        super().__init__()
        self.edition: Edition | None = None

    def show(self, edition: Edition | None) -> None:
        self.edition = edition
        self.refresh(layout=True)

    def render(self) -> Group:
        width = self.content_size.width or self.app.size.width - 4
        color = self.app.theme_variables["primary"]
        wide = width >= 100
        if width >= 46:
            name = Text(TITLE, color, no_wrap=True)
        else:
            name = Text("The Daily Edition", f"bold {color}")
        edition = self.edition
        now = datetime.fromtimestamp(edition.made) if edition else datetime.now()
        outlook = edition.forecast if edition else ""
        head = Table.grid(expand=True)
        if wide:
            head.add_column(width=28)
            head.add_column(ratio=1, justify="center")
            head.add_column(width=28, justify="right")
            left = Text("TODAY'S OUTLOOK\n", "bold") + Text(outlook or "Too early to tell", "not bold dim")
            right = Text("LATE CITY EDITION\n", "bold") + Text(
                f"Printed at {now:%H:%M}\non this computer" if edition else "", "not bold dim"
            )
            head.add_row(left, name, right)
        else:
            head.add_column(justify="center")
            head.add_row(name)
        date = f"{now:%A}, {now.day} {now:%B %Y}"
        parts = [f"No. {edition.number}" if edition else "", date, self.app.account.email if wide else (
            f"Printed at {now:%H:%M}" if edition else ""
        )]
        line = Table.grid(expand=True)
        line.add_column(ratio=1)
        line.add_column(justify="center", no_wrap=True)
        line.add_column(ratio=1, justify="right", no_wrap=True, overflow="ellipsis")
        line.add_row(*(Text(part, "bold" if i == 1 else "") for i, part in enumerate(parts)))
        rule = Text("═" * width, "dim", no_wrap=True)
        thin = Text("─" * width, "dim", no_wrap=True)
        extra = [Text(f"Outlook: {outlook}", "dim italic", justify="center")] if outlook and not wide else []
        return Group(head, rule, line, *extra, thin)


class Card(Static, can_focus=True):
    """An item on the page. Enter or a click opens it."""

    DEFAULT_CSS = """
    Card { height: auto; padding: 0 1; margin-bottom: 1; }
    Card.figure { margin-bottom: 0; }
    Card:hover { background: $surface; }
    Card:focus { background: $secondary; }
    """
    BINDINGS = [Binding("enter", "open", "Open")]

    class Opened(Message):
        def __init__(self, item: Story | Figure) -> None:
            super().__init__()
            self.item = item

    def __init__(self, item: Story | Figure, content, **kwargs) -> None:
        super().__init__(content, markup=False, **kwargs)
        self.item = item

    def on_click(self) -> None:
        self.action_open()

    def action_open(self) -> None:
        self.post_message(self.Opened(self.item))


class Heading(Static):
    DEFAULT_CSS = """
    Heading { height: 1; text-align: center; text-style: bold; color: $accent; margin: 0 1 1 1; }
    """

    def __init__(self, title: str) -> None:
        super().__init__(markup=False)
        self.heading = title.upper()

    def render(self) -> Text:
        room = max(0, self.size.width - len(self.heading) - 2)
        return Text.assemble(
            ("─" * (room // 2) + " ", "dim"), self.heading, (" " + "─" * (room - room // 2), "dim"),
            no_wrap=True,
        )


def full_date(when: int) -> str:
    then = datetime.fromtimestamp(when)
    return f"{then.day} {then:%B %Y}"


def lead_text(story: Story, now: float) -> Text:
    text = Text(story.title + "\n", "bold underline")
    text.append(f"By {story.who}, {ago(story.when, now)}\n\n", "not bold not underline dim")
    body = Text()
    body.append(text)
    if story.text:
        body.append(story.text + "\n\n")
    body.append(f"Why it leads: {story.why[:1].lower() + story.why[1:]}.", "italic dim")
    return body


def story_text(story: Story, when: str) -> Text:
    text = Text()
    text.append(story.title + "\n", "bold")
    text.append(f"{story.who}, {when}\n", "dim")
    if story.text:
        text.append(story.text + "\n")
    text.append(story.why, "italic dim")
    return text


def brief_text(story: Story) -> Text:
    text = Text()
    text.append(story.who.upper(), "bold")
    text.append(f"  {story.title}\n")
    if story.text:
        text.append(story.text + "\n", "dim")
    text.append(story.why, "italic dim")
    return text


def figure_text(figure: Figure) -> Table:
    row = Table.grid(padding=(0, 1, 0, 0))
    row.add_column(width=10, justify="right", no_wrap=True)
    row.add_column(ratio=1)
    row.add_row(Text(figure.value, "bold"), Text(figure.label, "dim"))
    return row


class StoryScreen(MailScreen):
    """The mail screen, opened on one message from the paper."""

    def __init__(self, story: Story) -> None:
        super().__init__(story.role)
        self.story: Story | None = story

    def _show_list(self, focus: str | None = None) -> None:
        super()._show_list(focus)
        story, self.story = self.story, None
        if story is None:
            return
        uids = set(story.uids)
        index = next((i for i, t in enumerate(self.rows) if t and uids & set(t.uids)), None)
        if index is not None:
            self.options.highlighted = index
            self._open(self.rows[index])
        else:  # too old to be in the list
            when = datetime.fromtimestamp(story.when)
            self._open(Thread(story.thread, [
                Summary(uid, story.sender, "", story.title, when, story.thread) for uid in story.uids
            ]))

    def action_back(self) -> None:
        if self.leave_reader_mode():
            return
        if self.focused is self.reader:
            self.app.pop_screen()  # back to the paper, not to the list
        else:
            super().action_back()


class EditionScreen(Screen):
    HORIZONTAL_BREAKPOINTS = [(0, "-one"), (74, "-two"), (136, "-three")]
    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("ctrl+r,f5", "reprint", "Print again"),
        Binding("j,down", "app.focus_next", "Next", show=False),
        Binding("k,up", "app.focus_previous", "Previous", show=False),
        Binding("left", "across(-1)", "Column left", show=False),
        Binding("right", "across(1)", "Column right", show=False),
        Binding("pagedown,space", "page(1)", "Page down", show=False),
        Binding("pageup", "page(-1)", "Page up", show=False),
    ]
    DEFAULT_CSS = """
    EditionScreen #paper { height: 1fr; padding: 0 1; }
    EditionScreen #columns, EditionScreen #inside, EditionScreen .column { height: auto; }
    EditionScreen #lead { margin-bottom: 1; }
    EditionScreen .column Static.note { padding: 0 1; margin-bottom: 1; color: $text-muted; height: auto; }
    EditionScreen #colophon { height: auto; text-align: center; color: $text-muted; margin: 1 0; }
    EditionScreen.-one #columns, EditionScreen.-one #inside { layout: vertical; }
    EditionScreen.-two #columns { layout: horizontal; }
    EditionScreen.-two #front { width: 50%; }
    EditionScreen.-two #inside { width: 50%; layout: vertical; border-left: solid $border 40%; }
    EditionScreen.-three #columns, EditionScreen.-three #inside { layout: horizontal; }
    EditionScreen.-three #front { width: 38%; }
    EditionScreen.-three #inside { width: 62%; border-left: solid $border 40%; }
    EditionScreen.-three #inside .column { width: 50%; }
    EditionScreen.-three #briefs { border-left: solid $border 40%; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.edition: Edition | None = None
        self.printing = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="paper", can_focus=False):
            yield Masthead()
            with Container(id="columns"):
                yield Vertical(id="front", classes="column")
                with Container(id="inside"):
                    yield Vertical(id="waiting", classes="column")
                    yield Vertical(id="briefs", classes="column")
            yield Static(id="colophon", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "The Daily Edition"

    def on_screen_resume(self) -> None:
        # A paper that's left open overnight is yesterday's.
        if not self.printing and not press.is_current(self.edition, time.time()):
            self._fetch()

    @work(exclusive=True, group="edition")
    async def _fetch(self, again: bool = False) -> None:
        self.printing = True
        client, loop = self.app.client, asyncio.get_running_loop()
        try:
            saved = await in_thread(press.load, client.account.email)
            if press.is_current(saved, time.time()) and not again:
                await self._show(saved)
                return

            def progress(step: str) -> None:
                loop.call_soon_threadsafe(self._note, step)

            self._note("Sending out the reporters…")
            try:
                fresh = await in_thread(press.build, client, None, progress)
            except Exception as error:
                if saved:
                    await self._show(saved)
                    old = "" if press.is_current(saved, time.time()) else " This is an earlier edition."
                    self._note(f"Couldn't print a new one: {error}.{old}")
                else:
                    self._note(f"The presses stopped: {error}. Press Ctrl+R to try again.")
                return
            await self._show(fresh)
        finally:
            self.printing = False

    def _note(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#colophon", Static).update(text)

    async def _show(self, edition: Edition) -> None:
        self.edition, now = edition, time.time()
        self.query_one(Masthead).show(edition)
        front: list = [Heading("Lead story")]
        if edition.lead:
            front.append(Card(edition.lead, lead_text(edition.lead, now), id="lead"))
        else:
            front.append(Static(QUIET, classes="note"))
        front += [Heading("By the numbers"), *(
            Card(f, figure_text(f), classes="figure") for f in edition.figures
        )]
        if not edition.scanned:
            hint = Figure("+", "Let Insights read your mail history for a better paper", "insights")
            front.append(Card(hint, figure_text(hint), classes="figure"))
        front += [Static(), Heading(f"On this day, {edition.past_title}" if edition.past else "On this day")]
        front += [Card(s, story_text(s, full_date(s.when))) for s in edition.past] or [Static(NO_PAST, classes="note")]
        waiting = [Heading("Waiting on you"), *(Card(s, story_text(s, ago(s.when, now))) for s in edition.waiting)]
        if not edition.waiting:
            waiting.append(Static(
                "Nobody else, as far as we can tell." if edition.lead else "Nobody, as far as we can tell.",
                classes="note",
            ))
        briefs = [Heading("Newsletters in brief"), *(Card(s, brief_text(s)) for s in edition.briefs)]
        if not edition.briefs:
            briefs.append(Static(NO_BRIEFS, classes="note"))
        async with self.batch():
            for name, items in (("front", front), ("waiting", waiting), ("briefs", briefs)):
                column = self.query_one(f"#{name}")
                await column.remove_children()
                await column.mount(*items)
        self._note("Picked by counting simple points on this computer. Nothing was sent anywhere or marked as read.")
        if self.app.screen is self and (cards := self.query(Card)):
            cards.first().focus(scroll_visible=False)

    def action_reprint(self) -> None:
        if not self.printing:
            self._fetch(again=True)

    def action_page(self, step: int) -> None:
        paper = self.query_one("#paper")
        paper.scroll_page_down() if step > 0 else paper.scroll_page_up()

    def action_across(self, step: int) -> None:
        """Focus the card beside this one."""
        here = self.focused
        if not isinstance(here, Card):
            return
        x, y = here.region.x, here.region.y
        beside = [
            c for c in self.query(Card)
            if (c.region.x - x) * step > 0
        ]
        if beside:
            nearest = min(beside, key=lambda c: (abs(c.region.x - x), abs(c.region.y - y)))
            nearest.focus()

    def on_card_opened(self, event: Card.Opened) -> None:
        item = event.item
        if isinstance(item, Story):
            self.app.push_screen(StoryScreen(item))
        elif item.opens == "insights":
            from gmail_tui.tui.screens.insights import InsightsScreen
            self.app.push_screen(InsightsScreen())
        elif item.opens == "people":
            from gmail_tui.tui.screens.people import PeopleScreen
            self.app.push_screen(PeopleScreen())
        else:
            self.app.push_screen(MailScreen())
