import time

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Input, Label, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from gmail_tui import insights, people
from gmail_tui.accounts import Account
from gmail_tui.compose import Draft
from gmail_tui.insights import Record, ago, duration
from gmail_tui.people import Person
from gmail_tui.tui.charts import bar, shades
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.scan import ScanDialog
from gmail_tui.tui.screens.split import MAX_ROWS, SplitScreen
from gmail_tui.tui.tasks import in_thread

NOT_READ = "No mail history yet.\n\nPress ctrl+r to read the headers of your recent mail."


def render_person(person: Person, owed: Record | None, quiet: bool, color: str) -> Text:
    now = time.time()
    text = Text(person.label + "\n", "bold")
    if person.nickname and person.name:
        text.append(person.name + "\n")
    text.append(person.address + "\n", "dim")
    if person.note:
        text.append(f"\n{person.note}\n", "italic")
    if not person.count:
        return text.append("\nNo mail with this person in what was read.")

    if owed:
        text.append(f"\n● You haven't replied to “{owed.subject or '(no subject)'}”, "
                    f"from {ago(owed.when, now)}.\n")
    if quiet:
        gap = duration(max(insights.DAY, people.usual_gap(person)))
        text.append(f"\n○ You may be losing touch. You used to write about every {gap}.\n")

    text.append("\n")
    top = max(len(person.received), len(person.sent))
    for label, count in (("From them", len(person.received)), ("From you", len(person.sent))):
        text.append(label.ljust(11), "dim")
        text.append(bar(count, top, 20), color)
        text.append(f" {count:,}\n")
    history = person.history
    text.append("Last mail  ", "dim")
    text.append(f"{ago(history[0].when, now)}, {'from you' if history[0].sent else 'from them'}\n")
    yours, theirs = insights.reply_times(history)
    for label, times in (("You reply", yours), ("They reply", theirs)):
        typical = insights.median_reply({"": times.get(person.address, [])})
        if typical is not None:
            text.append(label.ljust(11), "dim")
            text.append(f"in about {duration(typical)}\n")
    text.append("12 months  ", "dim")
    text.append(insights.sparkline(insights.monthly(history, now)), color)
    text.append("\n\nRecent subjects\n", "dim")
    for record in history[:8]:
        text.append("→ " if record.sent else "← ", color)
        text.append(f"{record.subject or '(no subject)'}")
        text.append(f"  {ago(record.when, now)}\n", "dim")
    return text


class EditPerson(ModalScreen[tuple[str, str] | None]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel"), ("ctrl+s", "save", "Save")]
    DEFAULT_CSS = "EditPerson TextArea { height: 6; } EditPerson Input { margin-bottom: 1; }"

    def __init__(self, person: Person) -> None:
        super().__init__()
        self.person = person

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(f"Only you can see these notes about {self.person.address}.", markup=False)
            yield Input(self.person.nickname, placeholder="Nickname", id="nickname")
            yield TextArea(self.person.note, id="note", tab_behavior="focus")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", id="save", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.action_save() if event.button.id == "save" else self.dismiss(None)

    def action_save(self) -> None:
        self.dismiss((self.query_one(Input).value.strip(), self.query_one(TextArea).text.strip()))


async def edit_person(app, person: Person, email: str = "") -> bool:
    """Ask for a nickname and note and save them, for the active account unless given another."""
    result = await app.push_screen_wait(EditPerson(person))
    if result is None:
        return False
    try:
        await in_thread(people.save_note, email or app.account.email, person.address, *result)
    except OSError as error:
        app.notify(f"Not saved: {error}", severity="error", markup=False)
        return False
    person.nickname, person.note = result
    return True


class PersonCard(ModalScreen[None]):
    """One person, over whatever is on screen."""

    BINDINGS = [
        ("escape,p", "dismiss", "Close"),
        ("c", "write", "Write to them"),
        ("n", "edit", "Nickname and note"),
    ]
    DEFAULT_CSS = "PersonCard .dialog { max-height: 90%; } PersonCard Static { height: auto; }"

    def __init__(self, address: str, name: str, seen: list[Record], account: Account | None = None) -> None:
        super().__init__()
        self.account = account or self.app.account
        self.person = Person(address.lower(), name)
        self.seen = seen  # used if the mail history hasn't been read yet
        self.owed: Record | None = None
        self.quiet = False

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog"):
            yield Static("Loading…", id="card", markup=False)
        yield Footer(show_command_palette=False)

    @work
    async def on_mount(self) -> None:
        email = self.account.email
        scan = await in_thread(insights.load, email)
        records = scan.records if scan else self.seen
        everyone = people.collect(records, await in_thread(people.load_notes, email))
        self.person = everyone.get(self.person.address, self.person)
        now = time.time()
        self.owed = next(
            (r for r in people.waiting(records, everyone, now) if r.address == self.person.address), None
        )
        self.quiet = self.person in people.losing_touch(everyone, now)
        self._show_card()
        if scan is None:
            self.query_one(".dialog").border_subtitle = "Only loaded mail. Insights reads more."

    def _show_card(self) -> None:
        color = shades(self.app)[-1]
        self.query_one("#card", Static).update(render_person(self.person, self.owed, self.quiet, color))

    def action_write(self) -> None:
        self.dismiss()
        self.app.push_screen(ComposeScreen(Draft(to=self.person.mailto), account=self.account))

    @work
    async def action_edit(self) -> None:
        if await edit_person(self.app, self.person, self.account.email):
            self._show_card()


class PeopleScreen(SplitScreen):
    BINDINGS = [
        ("c,enter", "write", "Write to them"),
        ("n", "edit", "Nickname and note"),
        ("f", "next_view", "Filter"),
        ("ctrl+r,f5", "rescan", "Read again"),
    ]
    VIEWS = ["Everyone", "Waiting for your reply", "Losing touch"]

    def __init__(self) -> None:
        super().__init__()
        self.people: dict[str, Person] = {}
        self.owed: dict[str, Record] = {}
        self.quiet: list[Person] = []
        self.shown: list[Person] = []
        self.view = 0
        self.scanned = True

    def on_mount(self) -> None:
        super().on_mount()
        self.title = "People"
        self._load()

    @work(exclusive=True, group="load")
    async def _load(self) -> None:
        email = self.app.account.email
        scan = await in_thread(insights.load, email)
        self.scanned = scan is not None
        records = scan.records if scan else []
        self.people = people.collect(records, await in_thread(people.load_notes, email))
        now = time.time()
        self.owed = {r.address: r for r in people.waiting(records, self.people, now)}
        self.quiet = people.losing_touch(self.people, now)
        self.refill()

    def refill(self) -> None:
        current = self.selected
        if self.view == 1:
            pool = [self.people[address] for address in self.owed]
        elif self.view == 2:
            pool = self.quiet
        else:
            pool = [p for p in self.people.values() if p.human]
        found = [p for p in pool if p.matches(self.query_text)]
        self.shown = found[:MAX_ROWS]
        self.rows.clear_options()
        self.rows.add_options([Option(self._row(p)) for p in self.shown]
                              or [Option("Nobody here", disabled=True)])
        panel = self.query_one("#split-list")
        panel.border_title = f"{self.VIEWS[self.view]} · {len(found):,}"
        panel.border_subtitle = "/ to narrow it down" if len(found) > MAX_ROWS else ""
        if self.shown:
            self.rows.highlighted = self.shown.index(current) if current in self.shown else 0
        self._show_detail()

    def _row(self, person: Person) -> Table:
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=1)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True, style="dim")
        mark = "●" if person.address in self.owed else "○" if person in self.quiet else ""
        when = ago(person.last, time.time()) if person.last else ""
        row.add_row(mark, Text(person.label), when)
        return row

    @property
    def selected(self) -> Person | None:
        index = self.rows.highlighted
        return self.shown[index] if index is not None and index < len(self.shown) else None

    def on_option_list_option_highlighted(self) -> None:
        self._show_detail()

    def _show_detail(self) -> None:
        detail, person = self.query_one("#detail", Static), self.selected
        if person:
            detail.update(render_person(
                person, self.owed.get(person.address), person in self.quiet, shades(self.app)[-1],
            ))
        else:
            detail.update("" if self.scanned else NOT_READ)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.action_write()

    def action_write(self) -> None:
        if person := self.selected:
            self.app.push_screen(ComposeScreen(Draft(to=person.mailto)))

    @work
    async def action_edit(self) -> None:
        person = self.selected
        if person and await edit_person(self.app, person):
            self.refill()

    def action_next_view(self) -> None:
        self.view = (self.view + 1) % len(self.VIEWS)
        self.refill()

    @work(exclusive=True, group="scan")
    async def action_rescan(self) -> None:
        old = await in_thread(insights.load, self.app.account.email)
        limit = old.limit if old else insights.LIMITS[0]
        if await self.app.push_screen_wait(ScanDialog(limit)):
            self.app.load_known_addresses()
            self._load()
