import asyncio
import threading
import time
from datetime import datetime

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, OptionList, ProgressBar, Static
from textual.widgets.option_list import Option

from gmail_tui import autopilot, insights
from gmail_tui.autopilot import MANUAL, PRACTICE, UNDONE, UNSURE, WOULD, Book, Item, Rule, Run
from gmail_tui.autopilot_ideas import Idea, ideas
from gmail_tui.autopilot_run import held_mail, let_go, run_by_hand, survey, undo
from gmail_tui.insights import Scan
from gmail_tui.rule_text import action_text, past_tense, write_rule
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.rule_editor import (
    LOOK_AT, RuleEditor, item_rows, message_table, plural, rule_lines,
)
from gmail_tui.tui.screens.split import SplitScreen
from gmail_tui.tui.tasks import in_thread

MOST = 5000  # newest inbox messages a rule can be run on by hand
RULES, IDEAS, ACTIVITY = range(3)
WELCOME = """\
Rules tidy your mail while gmail-tui is open.

Press n and write one the way you'd say it:

    newsletters from *@example.com older than 7 days → archive
    from my boss → star
    subject contains “invoice” → move to Bills

A new rule only practices: it shows what it would have done, and changes nothing until you switch it on.

Rules look at mail that arrives from then on. They never touch starred mail or delete anything for good, and everything they do can be undone here."""
NO_IDEAS = """\
Nothing to suggest right now.

Suggestions come from habits in your mail history, such as newsletters you never open. Insights on the home screen reads that history, and it stays on this computer."""


def when_text(at: int) -> str:
    then = datetime.fromtimestamp(at)
    day = insights.ago(at, time.time())
    return f"{then:%H:%M}" if day == "today" else day


class RunDialog(ModalScreen[tuple[Run, str] | None]):
    """Carries out a rule on messages the user agreed to. Can be stopped between batches."""

    BINDINGS = [("escape", "stop", "Stop")]

    def __init__(self, rule: Rule, items: list[Item]) -> None:
        super().__init__()
        self.rule = rule
        self.items = items
        self.stopped = threading.Event()

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Working…", id="run-status")
            yield ProgressBar(total=len(self.items), show_eta=False)
            with Horizontal(classes="buttons"):
                yield Button("Stop", id="stop")

    def on_mount(self) -> None:
        self._work()

    def on_button_pressed(self) -> None:
        self.action_stop()

    def action_stop(self) -> None:
        self.stopped.set()
        self.query_one("#run-status", Label).update("Stopping…")

    def _show_progress(self, done: int) -> None:
        if self.is_mounted:
            self.query_one(ProgressBar).update(progress=done)

    @work
    async def _work(self) -> None:
        loop, app = asyncio.get_running_loop(), self.app

        def progress(done: int) -> bool:
            loop.call_soon_threadsafe(self._show_progress, done)
            return not self.stopped.is_set()

        app.pending += 1
        try:
            result = await in_thread(run_by_hand, app.pilot.mail, self.rule, self.items, progress)
        except Exception as error:
            app.notify(str(error) or type(error).__name__, severity="error", timeout=10, markup=False)
            result = None
        finally:
            app.pending -= 1
        self.dismiss(result)


class AutopilotScreen(SplitScreen):
    BINDINGS = [
        ("n", "new", "New rule"),
        ("e", "edit", "Edit"),
        ("o", "switch", "On/practice"),
        ("r", "run_now", "Run on the inbox"),
        ("z", "undo", "Undo"),
        ("d", "delete", "Delete"),
        ("f", "next_view", "Next page"),
        Binding("J", "reorder(1)", "Move down", show=False),
        Binding("K", "reorder(-1)", "Move up", show=False),
    ]
    VIEWS = ["Rules", "Suggestions", "Activity"]

    def __init__(self) -> None:
        super().__init__()
        self.book = Book()
        self.scan: Scan | None = None
        self.folders: dict[str, str] = {}
        self.items: list[Item] | None = None  # the newest inbox messages, for showing matches
        self.shown: list[Rule | Idea | Run] = []
        self.view = RULES
        self.asked = False

    def on_mount(self) -> None:
        super().on_mount()
        self.title = "Autopilot"
        self._load()
        self._look()

    def on_screen_resume(self) -> None:
        self._load()

    @work(exclusive=True, group="load")
    async def _load(self) -> None:
        email = self.app.account.email
        self.book = await in_thread(autopilot.load, email)
        if self.scan is None:
            self.scan = await in_thread(insights.load, email)
        self.refill()
        held = next((r for r in self.book.rules if self.book.state(r).held), None)
        if held and not self.asked and self.app.screen is self:
            self.asked = True
            self.rows.highlighted = self.book.rules.index(held)
            self._decide(held)

    @work(exclusive=True, group="look")
    async def _look(self) -> None:
        """Read the inbox, for the matches next to each rule."""
        try:
            self.folders = {f.name: f.role for f in await in_thread(self.app.client.folders)}
            self.items, _ = await in_thread(self.app.pilot.mail.read, 0, LOOK_AT)
        except Exception as error:
            self._error(error)
            return
        self.refill()

    def _error(self, error: Exception | str) -> None:
        self.notify(str(error) or type(error).__name__, severity="error", timeout=8, markup=False)

    # --- the list ---

    def refill(self) -> None:
        index = self.rows.highlighted or 0
        suggested = ideas(self.scan, self.folders, self.book.rules, self.book.dismissed)
        everything = [self.book.rules, suggested, self.book.log]
        words = self.query_text.casefold().split()
        self.shown = [
            thing for thing in everything[self.view]
            if all(word in self._title(thing).casefold() for word in words)
        ]
        self.rows.clear_options()
        self.rows.add_options([Option(self._row(thing)) for thing in self.shown])
        if self.shown:
            self.rows.highlighted = min(index, len(self.shown) - 1)
        title = Text()
        for number, name in enumerate(self.VIEWS):
            count = f" {len(everything[number])}" if everything[number] else ""
            title.append(" · " if number else "")
            title.append(name + count, "reverse" if number == self.view else "")
        self.query_one("#split-list").border_title = title.markup
        self._show_detail()

    @staticmethod
    def _title(thing: Rule | Idea | Run) -> str:
        if isinstance(thing, Rule):
            return write_rule(thing)
        return f"{thing.who} {write_rule(thing.rule)}" if isinstance(thing, Idea) else thing.title

    def _status(self, rule: Rule) -> str:
        held = self.book.state(rule).held
        if held:
            return f"Paused: {plural(held)} waiting for you"
        if not rule.on:
            return "Practicing"
        return "On"

    def _row(self, thing: Rule | Idea | Run) -> Table:
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=1)
        row.add_column(ratio=1)
        row.add_column(justify="right", no_wrap=True, style="dim")
        if isinstance(thing, Rule):
            held = self.book.state(thing).held
            mark = "‖" if held else "●" if thing.on else "○"
            row.add_row(mark, Text(write_rule(thing), "bold" if thing.on else ""), "")
            row.add_row("", Text(self._status(thing), "bold" if held else "dim"), "")
        elif isinstance(thing, Idea):
            row.add_row("+", Text(thing.who, "bold"), Text(action_text(thing.rule)))
            row.add_row("", Text(thing.why, "dim"), "")
        else:
            left = [e for e in thing.items if e.state != UNDONE]
            what = "Practiced on" if thing.kind == PRACTICE else "Handled"
            text = f"{what} {plural(len(thing.items))}"
            if len(left) < len(thing.items):
                text += ", undone" if not left else f", {len(thing.items) - len(left)} undone"
            mark = "○" if thing.kind == PRACTICE else "↺" if not left else "●"
            row.add_row(mark, Text(text, "bold" if thing.kind != PRACTICE else ""),
                        when_text(thing.at))
            row.add_row("", Text(thing.title, "dim"), "")
        return row

    @property
    def selected(self) -> Rule | Idea | Run | None:
        index = self.rows.highlighted
        return self.shown[index] if index is not None and index < len(self.shown) else None

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        needed = {
            "edit": (RULES, IDEAS), "switch": (RULES,), "run_now": (RULES,), "undo": (ACTIVITY,),
            "delete": (RULES, IDEAS), "reorder": (RULES,),
        }.get(action)
        return needed is None or (self.view in needed and bool(self.shown))

    def on_option_list_option_highlighted(self) -> None:
        self._show_detail()

    def on_option_list_option_selected(self) -> None:
        if isinstance(self.selected, Run):
            self._pick_message(self.selected)
        else:
            self.action_edit()

    def action_next_view(self) -> None:
        self.view = (self.view + 1) % len(self.VIEWS)
        self.rows.highlighted = None
        self.refill()

    # --- details ---

    def _show_detail(self) -> None:
        self.refresh_bindings()
        thing, detail = self.selected, self.query_one("#detail", Static)
        if isinstance(thing, Rule):
            detail.update(self._rule_detail(thing))
        elif isinstance(thing, Idea):
            text = Text(f"{thing.why}\n\n", "bold")
            text.append(rule_lines(thing.rule))
            text.append("\n\nPress Enter to look at it and change it. It starts by practicing.\n"
                        "Press d if you don't want this suggestion.", "dim")
            detail.update(Group(text, *self._matches(thing.rule)))
        elif isinstance(thing, Run):
            detail.update(self._run_detail(thing))
        elif self.query_text:
            detail.update("Nothing matches.")
        else:
            detail.update([WELCOME, NO_IDEAS, "Nothing has happened yet."][self.view])

    def _rule_detail(self, rule: Rule) -> Group:
        state = self.book.state(rule)
        text = Text(f"{self._status(rule)}\n", "bold")
        if state.held:
            text.append(f"It asks before it touches more than {rule.cap} messages at once. "
                        "Press Enter to decide.\n")
        elif rule.on:
            text.append("It handles mail as it arrives, while gmail-tui is open.\n", "dim")
        else:
            text.append("It changes nothing, and only notes what it would have done. "
                        "Press o to switch it on.\n", "dim")
        if state.error:
            text.append(f"Last time something went wrong: {state.error}\n", "bold")
        text.append("\n")
        text.append(rule_lines(rule))
        runs = [r for r in self.book.log if r.rule == rule.id]
        done = [e for r in runs if r.kind != PRACTICE for e in r.items if e.state != UNDONE]
        practiced = [e for r in runs if r.kind == PRACTICE for e in r.items]
        parts = [text]
        if done:
            parts.append(Text(f"\nHas {past_tense(rule)} {plural(len(done))}. See Activity.", "dim"))
        if practiced and not rule.on:
            parts += [Text(f"\nWould have {past_tense(rule)}\n", "bold"),
                      message_table([(e.sender, e.subject, e.when) for e in practiced], 15)]
        return Group(*parts, *self._matches(rule))

    def _matches(self, rule: Rule) -> list:
        if self.items is None:
            return []
        plan = autopilot.plan(rule, self.items, time.time())
        if not plan.items:
            return [Text("\nNothing in the inbox matches it now.", "dim")]
        return [Text(f"\nAlready in the inbox: {plural(len(plan.items))}\n", "bold"),
                message_table(item_rows(plan.items), 15)]

    def _run_detail(self, run: Run) -> Group:
        text = Text(f"{run.title}\n", "bold")
        when = datetime.fromtimestamp(run.at)
        how = {PRACTICE: "Only practice, nothing was changed", MANUAL: "You ran it on the inbox"}
        text.append(f"{how.get(run.kind, 'Ran by itself')}, {when:%a %b} {when.day}, {when:%H:%M}\n", "dim")
        if any(e.state == UNSURE for e in run.items):
            text.append("\nThe connection broke, so messages marked ? may not have been changed.\n")
        if any(e.undoable for e in run.items):
            text.append("\nPress z to undo all of it, or Enter to undo one message.\n", "dim")
        table = Table.grid(expand=True, padding=(0, 1, 0, 0))
        table.add_column(width=1)
        table.add_column(ratio=2, no_wrap=True, overflow="ellipsis")
        table.add_column(ratio=3, no_wrap=True, overflow="ellipsis")
        marks = {UNDONE: "↺", UNSURE: "?", WOULD: "○"}
        for entry in run.items[:100]:
            style = "dim strike" if entry.state == UNDONE else ""
            table.add_row(marks.get(entry.state, "✓"), Text(entry.sender, style),
                          Text(entry.subject or "(no subject)", style or "dim"))
        return Group(text, table)

    # --- changing rules ---

    async def _keep(self, change) -> bool:
        """Change the rules on disk and show them."""
        def write():
            with autopilot.changing(self.app.account.email, create=True) as book:
                change(book)

        try:
            await in_thread(write)
        except OSError as error:
            self._error(f"Couldn't save: {error}")
            return False
        self.app.pilot.soon()
        self._load()
        return True

    @work(exclusive=True, group="change")
    async def action_new(self) -> None:
        await self._add(None)

    async def _add(self, start: Rule | None) -> None:
        rule = await self.app.push_screen_wait(RuleEditor(start))
        if rule is None:
            return
        rule.on, rule.since = False, int(time.time())
        self.view = RULES
        if await self._keep(lambda book: book.put(rule)):
            self.rows.highlighted = None
            self.notify("Saved. It's practicing until you switch it on with o.")

    @work(exclusive=True, group="change")
    async def action_edit(self) -> None:
        thing = self.selected
        if isinstance(thing, Idea):
            await self._add(thing.rule)
            return
        if not isinstance(thing, Rule):
            return
        if self.book.state(thing).held:
            self._decide(thing)
            return
        rule = await self.app.push_screen_wait(RuleEditor(thing))
        if rule is None or rule == thing:
            return
        rule.on = thing.on and rule.same_as(thing)
        rule.since = thing.since if rule.same_as(thing) else int(time.time())

        def change(book: Book) -> None:
            state = book.state(rule)
            book.put(rule)
            if rule.since == thing.since:  # only the limit changed
                book.states[rule.id] = state

        if await self._keep(change) and thing.on and not rule.on:
            self.notify("It's a different rule now, so it's practicing again.")

    @work(exclusive=True, group="change")
    async def action_switch(self) -> None:
        rule = self.selected
        if not isinstance(rule, Rule):
            return
        if not rule.on:
            practiced = sum(len(r.items) for r in self.book.log if r.rule == rule.id and r.kind == PRACTICE)
            question = Text("Switch this rule on?\n\n")
            question.append(rule_lines(rule))
            question.append(
                f"\n\nWhile practicing it would have {past_tense(rule)} {plural(practiced)}. " if practiced
                else "\n\nIt hasn't had anything to practice on yet. "
            )
            question.append("Once it's on, it handles new mail. Mail that's already here stays as it is.")
            if not await self.app.push_screen_wait(Confirm(question.plain, "Switch on")):
                return

        def change(book: Book) -> None:
            if saved := book.rule(rule.id):
                saved.on, saved.since = not rule.on, int(time.time())
                book.states.pop(rule.id, None)

        await self._keep(change)

    @work(exclusive=True, group="change")
    async def action_delete(self) -> None:
        thing = self.selected
        if isinstance(thing, Idea):
            await self._keep(lambda book: book.dismissed.append(thing.key))
        elif isinstance(thing, Rule) and await self.app.push_screen_wait(Confirm(
            f"Delete this rule?\n\n{write_rule(thing)}\n\nWhat it did stays in Activity.", "Delete",
        )):
            await self._keep(lambda book: book.remove(thing.id))

    @work(exclusive=True, group="change")
    async def action_reorder(self, step: int) -> None:
        rule = self.selected
        if not isinstance(rule, Rule) or self.query_text:
            return

        def change(book: Book) -> None:
            index = next((i for i, r in enumerate(book.rules) if r.id == rule.id), None)
            if index is not None and 0 <= index + step < len(book.rules):
                book.rules.insert(index + step, book.rules.pop(index))

        index = self.rows.highlighted
        if await self._keep(change):
            self.rows.highlighted = max(0, min(index + step, len(self.shown) - 1))

    # --- running by hand ---

    async def _carry_out(self, rule: Rule, items: list[Item]) -> bool:
        result = await self.app.push_screen_wait(RunDialog(rule, items))
        self._load()
        self._look()
        self.app.pilot.refresh_mail()
        if result is None:
            return False
        run, error = result
        if error:
            self._error(error)
        done = len(run.items)
        self.notify(f"{plural(done)} {past_tense(rule)}"
                    + ("" if done == len(items) else f", out of {len(items):,}"), markup=False)
        return done == len(items)

    @work(exclusive=True, group="change")
    async def action_run_now(self) -> None:
        rule = self.selected
        if not isinstance(rule, Rule):
            return
        self.notify("Counting…", timeout=2)
        try:
            plan, read, total = await in_thread(survey, self.app.pilot.mail, rule, MOST, time.time())
        except Exception as error:
            self._error(error)
            return
        if not plan.items:
            self.notify("Nothing in the inbox matches it.")
            return
        await self._ask_and_run(rule, plan.items, plan.starred, read, total)

    async def _ask_and_run(self, rule: Rule, items: list[Item], starred: int, read: int, total: int) -> bool:
        lines = "\n".join(
            f"    {sender[:24]}: {subject[:36] or '(no subject)'}" for sender, subject, _ in item_rows(items)[:6]
        )
        more = f"\n    and {len(items) - 6:,} more" if len(items) > 6 else ""
        notes = []
        if starred:
            notes.append(f"{plural(starred)} will stay because of a star.")
        if read < total:
            notes.append(f"This covers the newest {read:,} of {total:,} messages.")
        notes.append("You can undo it in Activity.")
        what = action_text(rule)
        if not await self.app.push_screen_wait(Confirm(
            f"{what[0].upper() + what[1:]}: {plural(len(items))} in your inbox?\n\n{lines}{more}\n\n"
            + " ".join(notes), f"Do it for {len(items):,}",
        )):
            return False
        return await self._carry_out(rule, items)

    @work(exclusive=True, group="change")
    async def _decide(self, rule: Rule) -> None:
        """Ask about a rule that paused itself because it matched too much."""
        try:
            plan = await in_thread(held_mail, self.app.pilot.mail, rule, time.time())
        except Exception as error:
            self._error(error)
            return
        email, items = self.app.account.email, plan.items
        if not items:
            await in_thread(let_go, email, rule, [])
            self._load()
            self.notify("Nothing is waiting any more, so the rule carries on.")
            return
        choice = await self.app.push_screen_wait(Pick(
            f"This rule paused itself. It wants to handle {plural(len(items))} at once, "
            f"and its limit is {rule.cap}.\n\n{write_rule(rule)}",
            ["Keep it paused for now", f"Show me, then do it for {len(items):,}",
             "Leave these alone and carry on", "Go back to practicing"],
        ))
        if choice == 1 and await self._ask_and_run(rule, items, plan.starred, 0, 0):
            await in_thread(let_go, email, rule, [])
        elif choice == 2:
            await in_thread(let_go, email, rule, items)
        elif choice == 3:
            def change(book: Book) -> None:
                if saved := book.rule(rule.id):
                    saved.on, saved.since = False, int(time.time())
                    book.states.pop(rule.id, None)
            await self._keep(change)
        self._load()

    # --- undo ---

    @work(exclusive=True, group="change")
    async def action_undo(self) -> None:
        run = self.selected
        if not isinstance(run, Run):
            return
        count = sum(e.undoable for e in run.items)
        if not count:
            self.notify("Practice didn't change anything" if run.kind == PRACTICE else "Already undone")
            return
        if await self.app.push_screen_wait(Confirm(
            f"Put {plural(count)} back the way {'it was' if count == 1 else 'they were'}?\n\n"
            "Rules will leave them alone afterwards.", f"Undo {count:,}",
        )):
            await self._undo(run, None)

    @work(exclusive=True, group="change")
    async def _pick_message(self, run: Run) -> None:
        entries = [e for e in run.items if e.undoable]
        if not entries:
            return
        index = await self.app.push_screen_wait(Pick(
            "Undo which message?", [f"{e.sender}: {e.subject or '(no subject)'}" for e in entries],
        ))
        if index is not None:
            await self._undo(run, {entries[index].key})

    async def _undo(self, run: Run, keys: set[str] | None) -> None:
        self.app.pending += 1
        self.notify("Undoing…", timeout=2)
        try:
            count, problems = await in_thread(undo, self.app.pilot.mail, run.id, keys)
        except Exception as error:
            self._error(error)
            return
        finally:
            self.app.pending -= 1
            self._load()
        if problems:
            more = f" ({len(problems) - 1} more like this)" if len(problems) > 1 else ""
            self._error(problems[0] + more)
        if count:
            self.notify(f"Put back {plural(count)}")
        self._look()
        self.app.pilot.refresh_mail()
