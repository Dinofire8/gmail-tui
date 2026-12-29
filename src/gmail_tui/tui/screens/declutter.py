import time

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, OptionList, ProgressBar, Static
from textual.widgets.option_list import Option

from gmail_tui import insights, unsubscribe
from gmail_tui.insights import Scan, Sender, ago
from gmail_tui.tui.charts import shades
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.people import PersonCard
from gmail_tui.tui.screens.split import MAX_ROWS, SplitScreen
from gmail_tui.tui.screens.unsubscribe import day_of, unsubscribe_from
from gmail_tui.tui.tasks import in_thread

BATCH = 100


class MoveDialog(ModalScreen[int]):
    """Moves messages to Trash in batches. Returns how many were moved."""

    BINDINGS = [("escape", "stop", "Stop")]

    def __init__(self, found: list[tuple[str, list[int], bytes]]) -> None:
        super().__init__()
        self.found = found  # folder, uids and validity, from find_from
        self.total = sum(len(uids) for _, uids, _ in found)
        self.stopped = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Moving to Trash…", id="move-status")
            yield ProgressBar(total=self.total, show_eta=False)
            with Horizontal(classes="buttons"):
                yield Button("Stop", id="stop")

    def on_mount(self) -> None:
        self._move()

    def on_button_pressed(self) -> None:
        self.action_stop()

    def action_stop(self) -> None:
        self.stopped = True
        self.query_one("#move-status", Label).update("Stopping…")

    @work
    async def _move(self) -> None:
        app, done = self.app, 0
        email, client = app.account.email, app.client
        app.pending += 1
        try:
            for folder, uids, validity in self.found:
                moved = []
                try:
                    for start in range(0, len(uids), BATCH):
                        if self.stopped:
                            break
                        batch = uids[start:start + BATCH]
                        await in_thread(client.move_batch, folder, batch, validity, "trash")
                        moved += batch
                        done += len(batch)
                        self.query_one(ProgressBar).update(progress=done)
                finally:
                    if moved:
                        await in_thread(insights.drop, email, folder, moved)
        except Exception as error:
            app.notify(str(error), severity="error", timeout=10, markup=False)
        finally:
            app.pending -= 1
        self.dismiss(done)


class DeclutterScreen(SplitScreen):
    BINDINGS = [
        ("x", "unsubscribe", "Unsubscribe"),
        ("t", "trash", "Trash everything"),
        ("p", "person", "Person"),
        ("s", "next_view", "Sort"),
    ]
    VIEWS = ["Most ignored", "Most mail", "Unsubscribed"]

    def __init__(self) -> None:
        super().__init__()
        self.scan = Scan()
        self.history: dict[str, dict] = {}
        self.late: dict[str, int] = {}
        self.senders: list[Sender] = []
        self.shown: list[Sender] = []
        self.view = 0

    def on_mount(self) -> None:
        super().on_mount()
        self.title = "Declutter"
        self._load()

    @work(exclusive=True, group="load")
    async def _load(self) -> None:
        email = self.app.account.email
        self.scan = await in_thread(insights.load, email) or Scan()
        self.history = await in_thread(unsubscribe.load_history, email)
        self.late = unsubscribe.late_mail(self.scan.records, self.history)
        self.refill()

    def refill(self) -> None:
        index = self.rows.highlighted or 0
        if self.view == 0:
            pool = insights.clutter(self.scan.records)
        else:
            pool = insights.by_sender(self.scan.records)
        if self.view == 2:
            pool = sorted(
                (s for s in pool if s.address in self.history),
                key=lambda s: -self.late.get(s.address, 0),
            )
        words = self.query_text.casefold().split()
        found = [s for s in pool if all(w in f"{s.name} {s.address}".casefold() for w in words)]
        self.shown = found[:MAX_ROWS]
        self.rows.clear_options()
        self.rows.add_options([Option(self._row(s)) for s in self.shown]
                              or [Option("Nothing to clean up here", disabled=True)])
        if self.shown:
            self.rows.highlighted = min(index, len(self.shown) - 1)
        total = sum(s.count for s in found)
        self.query_one("#split-list").border_title = (
            f"{self.VIEWS[self.view]} · {len(found):,} senders · {total:,} messages"
        )
        self._show_detail()

    def _status(self, sender: Sender) -> str:
        entry = self.history.get(sender.address)
        if not entry:
            return ""
        if sender.address in self.late:
            return "still mailing after you unsubscribed"
        return f"unsubscribed {day_of(entry['at'])}"

    def _row(self, sender: Sender) -> Table:
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=1)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True)
        row.add_row("!" if sender.address in self.late else "",
                    Text(sender.label, "bold"), f"{sender.count:,}")
        read = f"{round(100 * sender.read_share)}% read"
        row.add_row("", Text(self._status(sender) or sender.address, "dim"), Text(read, "dim"))
        return row

    @property
    def selected(self) -> Sender | None:
        index = self.rows.highlighted
        return self.shown[index] if index is not None and index < len(self.shown) else None

    def on_option_list_option_highlighted(self) -> None:
        self._show_detail()

    def _show_detail(self) -> None:
        sender, now = self.selected, time.time()
        if not sender:
            self.query_one("#detail", Static).update("")
            return
        text = Text(sender.label + "\n", "bold")
        text.append(sender.address + "\n\n", "dim")
        color = shades(self.app)[-1]
        opened = sender.count - sender.unread
        rate = sender.per_month
        for label, value in (
            ("Messages", f"{sender.count:,}, about {rate:.0f} a month" if rate >= 1 else f"{sender.count:,}"),
            ("Read", f"{opened:,} ({round(100 * sender.read_share)}%)"),
            ("Latest", ago(sender.last, now)),
        ):
            text.append(label.ljust(13), "dim")
            text.append(value + "\n")
        text.append("12 months".ljust(13), "dim")
        text.append(insights.sparkline(insights.monthly(sender.records, now)) + "\n", color)
        text.append("Unsubscribe".ljust(13), "dim")
        found = unsubscribe.methods(self.scan.lists.get(sender.address, ("", 0, ""))[2])
        text.append(f"through {found[0].host}, press x\n" if found else "not offered\n")
        if entry := self.history.get(sender.address):
            text.append(f"\nYou unsubscribed on {day_of(entry['at'])}, through {entry.get('host', '')}.")
            if late := self.late.get(sender.address):
                text.append(f" {late} more came after the 10 days they get to stop.")
            text.append("\n")
        text.append("\nRecent subjects\n", "dim")
        for record in sender.records[:10]:
            text.append("● " if record.unread else "  ", color)
            text.append(record.subject or "(no subject)")
            text.append(f"  {ago(record.when, now)}\n", "dim")
        self.query_one("#detail", Static).update(text)

    @work(exclusive=True, group="pick")
    async def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if not (sender := self.selected):
            return
        index = await self.app.push_screen_wait(Pick(
            sender.label, ["Unsubscribe", "Move everything to Trash", "See this sender's card"]
        ))
        if index is not None:
            (self.action_unsubscribe, self.action_trash, self.action_person)[index]()

    @work(exclusive=True, group="change")
    async def action_unsubscribe(self) -> None:
        if not (sender := self.selected):
            return
        if sender.address not in self.scan.lists:
            self.notify("This sender doesn't offer a way to unsubscribe")
            return
        done = await unsubscribe_from(
            self.app, sender.label, sender.address, *self.scan.lists[sender.address]
        )
        if done:
            self._load()

    @work(exclusive=True, group="change")
    async def action_trash(self) -> None:
        if not (sender := self.selected):
            return
        client = self.app.client
        self.notify("Counting…", timeout=2)
        found, lines, starred = [], [], 0
        try:
            for folder in insights.folders_to_scan(await in_thread(client.folders)):
                if folder.role == "sent":
                    continue
                uids, kept, validity = await in_thread(client.find_from, folder.name, sender.address)
                starred += kept
                if uids:
                    found.append((folder.name, uids[::-1], validity))
                    lines.append(f"    {folder.label}: {len(uids):,}")
        except Exception as error:
            self.notify(str(error), severity="error", timeout=8, markup=False)
            return
        total = sum(len(uids) for _, uids, _ in found)
        kept = f"{starred:,} starred message{'s' if starred > 1 else ''} will stay." if starred else ""
        if not total:
            self.notify(f"Nothing to move. {kept}".strip())
            return
        messages = f"{total:,} message{'s' if total > 1 else ''}"
        if not await self.app.push_screen_wait(Confirm(
            f"Move {messages} from {sender.label} ({sender.address}) to Trash?\n\n"
            + "\n".join(lines) + (f"\n\n{kept}" if kept else "")
            + f"\n\nYou can get them back until {self.app.account.provider.name} empties the Trash.",
            f"Move {messages}",
        )):
            return
        moved = await self.app.push_screen_wait(MoveDialog(found))
        self.notify(
            f"Moved {moved:,} to Trash" + ("" if moved == total else f", out of {total:,}")
        )
        self._load()

    def action_person(self) -> None:
        if sender := self.selected:
            self.app.push_screen(PersonCard(sender.address, sender.name, self.scan.records))

    def action_next_view(self) -> None:
        self.view = (self.view + 1) % len(self.VIEWS)
        self.rows.highlighted = None
        self.refill()
