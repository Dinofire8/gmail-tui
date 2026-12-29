import time
from copy import deepcopy
from dataclasses import replace

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Checkbox, Footer, Header, Input, Label, Select, Static

from gmail_tui import autopilot, people
from gmail_tui.autopilot import Item, Rule
from gmail_tui.insights import ago
from gmail_tui.models import display_name
from gmail_tui.rule_text import (
    EXAMPLE, NOT_TARGETS, Known, NotUnderstood, age_text, explain, names_of, read_addresses, read_age,
    read_rule, read_words, write_rule,
)
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.tasks import in_thread

LOOK_AT = 500  # newest inbox messages the preview is based on
ANY = "any"
KINDS = [("Any mail", ANY), ("Newsletters and lists", True), ("Not newsletters", False)]
STATES = [("Read or unread", ANY), ("Only unread", True), ("Only read", False)]
MOVES = [("Leave it in the inbox", ""), ("Archive", "archive"), ("Move to Trash", "trash")]
HINT = f"Say it in your own words, or fill in the form. For example:\n{EXAMPLE}"


def rule_lines(rule: Rule) -> Text:
    text = Text()
    for word, line in explain(rule):
        text.append(f"{word:>4}  ", "bold")
        text.append(line + "\n")
    text.rstrip()
    return text


def message_table(rows: list[tuple[str, str, int]], limit: int = 60) -> Table:
    """Sender, subject and date, one message a line."""
    table = Table.grid(expand=True, padding=(0, 1, 0, 0))
    table.add_column(ratio=2, no_wrap=True, overflow="ellipsis")
    table.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
    table.add_column(justify="right", no_wrap=True, style="dim")
    for sender, subject, when in rows[:limit]:
        table.add_row(Text(sender), Text(subject or "(no subject)", "dim"), ago(when, time.time()))
    if len(rows) > limit:
        table.add_row(Text(f"and {len(rows) - limit:,} more", "dim italic"), "", "")
    return table


def item_rows(items: list[Item]) -> list[tuple[str, str, int]]:
    return [
        (display_name(i.summary.sender), i.summary.subject, int(i.summary.date.timestamp()))
        for i in reversed(items)
    ]


def plural(count: int, noun: str = "message") -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"


async def known_names(app) -> Known:
    """What names and folders a sentence can use. Works without a connection, minus the folders."""
    account, client = app.account, app.client
    everyone = await in_thread(people.load, account.email)
    try:
        folders = await in_thread(client.folders)
    except Exception:
        folders = []
    return Known(account.email, names_of(everyone), folders)


class RuleEditor(Screen[Rule | None]):
    """Build a rule from a sentence or a form. Each follows the other."""

    BINDINGS = [("ctrl+s", "save", "Save"), ("escape", "close", "Back")]
    DEFAULT_CSS = """
    RuleEditor #sentence { border: round $border 50%; margin: 0; height: 3; }
    RuleEditor #sentence:focus { border: round $accent; }
    RuleEditor #reading { height: auto; min-height: 3; padding: 0 2; }
    RuleEditor #reading.error { color: $text-error; }
    RuleEditor #rule-parts { height: 1fr; }
    RuleEditor #rule-form { width: 1fr; border: round $border 50%; padding: 0 1; }
    RuleEditor #rule-preview { width: 1fr; border: round $border 50%; padding: 0 1; }
    RuleEditor #rule-preview:focus { border: round $accent; }
    RuleEditor #rule-form .row { height: 1; margin-bottom: 1; }
    RuleEditor #rule-form .row Label { width: 18; color: $text-muted; }
    RuleEditor #rule-form Input { width: 1fr; }
    RuleEditor #rule-form Select { width: 1fr; }
    RuleEditor #rule-form Checkbox { margin-right: 2; }
    RuleEditor #rule-form .section { text-style: bold; color: $accent; margin-bottom: 1; }
    RuleEditor #rule-found { height: auto; }
    RuleEditor.-narrow #rule-parts { layout: vertical; }
    RuleEditor.-narrow #rule-form { width: 100%; height: 3fr; }
    RuleEditor.-narrow #rule-preview { width: 100%; height: 2fr; min-height: 5; }
    """

    def __init__(self, rule: Rule | None = None) -> None:
        super().__init__()
        self.original = rule
        self.rule = deepcopy(rule) if rule else Rule()
        self.problem = self.rule.problem
        self.known = Known()
        self.items: list[Item] | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        sentence = Input(write_rule(self.rule) if self.original else "", placeholder=EXAMPLE, id="sentence")
        sentence.border_title = "The rule"
        yield sentence
        yield Static(HINT, id="reading", markup=False)
        with Horizontal(id="rule-parts"):
            with VerticalScroll(id="rule-form", can_focus=False):
                yield Static("Which mail", classes="section")
                yield from self._row("From", Input(placeholder="sam@example.com, *@example.org", id="senders", compact=True))
                yield from self._row("Sender contains", Input(placeholder="any part of a name or address", id="sender_has", compact=True))
                yield from self._row("To", Input(placeholder="me, team@example.com", id="recipients", compact=True))
                yield from self._row("Subject contains", Input(placeholder="invoice, receipt", id="subject_has", compact=True))
                yield from self._row("Kind", Select(KINDS, allow_blank=False, id="lists", compact=True))
                yield from self._row("State", Select(STATES, allow_blank=False, id="unread", compact=True))
                yield from self._row("Older than", Input(placeholder="7 days", id="older", compact=True))
                yield Static("What to do", classes="section")
                with Horizontal(classes="row"):
                    yield Checkbox("Mark read", id="mark_read", compact=True)
                    yield Checkbox("Star", id="star", compact=True)
                yield from self._row("Then", Select(MOVES, allow_blank=False, id="move", compact=True))
                yield from self._row("Ask if more than", Input(str(self.rule.cap), type="integer", id="cap", compact=True))
            with VerticalScroll(id="rule-preview"):
                yield Static("Reading the inbox…", id="rule-found", markup=False)
        yield Footer(show_command_palette=False)

    @staticmethod
    def _row(label: str, widget) -> ComposeResult:
        with Horizontal(classes="row"):
            yield Label(label)
            yield widget

    def on_mount(self) -> None:
        self.title = "Edit rule" if self.original else "New rule"
        self.query_one("#rule-preview").border_title = "In your inbox now"
        self.query_one("#sentence").focus()
        self._show_form()
        self._show_reading()
        self._prepare()

    @work
    async def _prepare(self) -> None:
        self.known = await known_names(self.app)
        with self.prevent(Select.Changed):
            self.query_one("#move", Select).set_options(MOVES + [
                (f"Move to {f.label}", f"folder:{f.name}") for f in self.known.folders
                if f.role not in (*NOT_TARGETS, "archive", "trash")
            ])
        self._show_form()
        text = self.query_one("#sentence", Input).value
        if text and (self.problem or self.rule.move == "folder"):
            self._read_sentence()  # it may have needed the names or folders
        try:
            self.items, _ = await in_thread(self.app.pilot.mail.read, 0, LOOK_AT)
        except Exception as error:
            self.query_one("#rule-found", Static).update(f"Can't show a preview.\n\n{error}")
            return
        self._show_preview()

    # --- keeping the sentence and the form together ---

    @on(Input.Changed, "#sentence")
    def _read_sentence(self) -> None:
        text = self.query_one("#sentence", Input).value
        try:
            read = read_rule(text, self.known)
        except NotUnderstood as error:
            self.problem = str(error) if text.strip() else HINT
        else:
            self.problem = ""
            self.rule = replace(read, id=self.rule.id, cap=self.rule.cap)
            self._show_form()
        self._show_reading()
        self._show_preview()

    def _show_form(self) -> None:
        rule = self.rule
        with self.prevent(Input.Changed, Select.Changed, Checkbox.Changed):
            for name in ("senders", "sender_has", "recipients", "subject_has"):
                self.query_one(f"#{name}", Input).value = ", ".join(getattr(rule, name))
            self.query_one("#older", Input).value = age_text(rule.older) if rule.older else ""
            for name in ("lists", "unread"):
                value = getattr(rule, name)
                self.query_one(f"#{name}", Select).value = ANY if value is None else value
            for name in ("mark_read", "star"):
                self.query_one(f"#{name}", Checkbox).value = getattr(rule, name)
            move = f"folder:{rule.folder}" if rule.move == "folder" else rule.move
            choice = self.query_one("#move", Select)
            if move in [value for _, value in choice._options]:
                choice.value = move

    @on(Input.Changed, "#rule-form Input")
    @on(Select.Changed)
    @on(Checkbox.Changed)
    def _read_form(self) -> None:
        def value(name: str):
            return self.query_one(f"#{name}").value

        rule = replace(self.rule)
        move = value("move")
        folder = move.removeprefix("folder:") if move.startswith("folder:") else ""
        label = next((f.label for f in self.known.folders if f.name == folder), "")
        self.problem = ""
        try:
            rule.senders = read_addresses(value("senders"), self.known)
            rule.recipients = read_addresses(value("recipients"), self.known)
            rule.older = read_age(value("older"))
        except NotUnderstood as error:
            self.problem = str(error)
        rule.sender_has, rule.subject_has = read_words(value("sender_has")), read_words(value("subject_has"))
        for name in ("lists", "unread"):
            setattr(rule, name, None if value(name) == ANY else value(name))
        rule.mark_read, rule.star = value("mark_read"), value("star")
        rule.move, rule.folder, rule.label = ("folder", folder, label) if folder else (move, "", "")
        if value("cap").isdigit() and int(value("cap")) > 0:
            rule.cap = int(value("cap"))
        else:
            self.problem = self.problem or "Enter how many messages it may touch before it asks."
        self.rule = rule
        self.problem = self.problem or rule.problem
        if not self.problem:
            with self.prevent(Input.Changed):
                self.query_one("#sentence", Input).value = write_rule(rule)
        self._show_reading()
        self._show_preview()

    def _show_reading(self) -> None:
        reading = self.query_one("#reading", Static)
        empty = not self.query_one("#sentence", Input).value.strip() and self.rule.same_as(Rule())
        if self.problem:
            reading.update(HINT if empty else self.problem)
        else:
            reading.update(rule_lines(self.rule))
        reading.set_class(bool(self.problem) and not empty, "error")

    def _show_preview(self) -> None:
        if self.items is None:
            return
        found = self.query_one("#rule-found", Static)
        if self.problem:
            found.update("The messages this rule matches appear here.")
            return
        plan = autopilot.plan(self.rule, self.items, time.time())
        table = Table.grid(expand=True)
        newest = f"the newest {len(self.items):,} messages" if len(self.items) == LOOK_AT else plural(len(self.items))
        summary = Text(f"Matches {plural(len(plan.items))}", "bold")
        summary.append(f" out of {newest}.", "not bold")
        if plan.starred:
            summary.append(f" {plan.starred} more stay{'s' if plan.starred == 1 else ''}: starred.", "not bold")
        table.add_row(summary)
        table.add_row("")
        if plan.items:
            table.add_row(message_table(item_rows(plan.items)))
        found.update(table)

    # --- leaving ---

    def action_save(self) -> None:
        if self.problem:
            self.notify(self.problem if self.problem != HINT else "Describe the rule first.",
                        severity="error", markup=False)
            return
        self.dismiss(self.rule)

    @on(Input.Submitted, "#sentence")
    def _submitted(self) -> None:
        self.action_save()

    @work(exclusive=True, group="close")
    async def action_close(self) -> None:
        changed = not self.rule.same_as(self.original or Rule()) or self.problem and self.problem != HINT and (
            self.query_one("#sentence", Input).value.strip()
        )
        if changed and not await self.app.push_screen_wait(Confirm("Discard this rule?", "Discard")):
            return
        self.dismiss(None)
