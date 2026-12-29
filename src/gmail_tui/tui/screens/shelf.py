"""The Shelf: every file anyone sent, in one place."""

import asyncio
import threading
from collections import Counter
from collections.abc import Callable

from rich.console import Group
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import unified
from gmail_tui.models import Attachment, Thread
from gmail_tui.shelf import files, sniff
from gmail_tui.shelf.files import ALL, SORTS, VIEWS, Entry, Pile, arrange, pile_up, readable_size
from gmail_tui.shelf.index import Shelf, coverage
from gmail_tui.shelf.preview import Preview, preview
from gmail_tui.store import Hit
from gmail_tui.tui import changes
from gmail_tui.tui.changes import Change
from gmail_tui.tui.charts import bar
from gmail_tui.tui.file_view import (
    draw, fact_table, forward_files, save_files, too_large, warning_text,
)
from gmail_tui.tui.offline import is_offline
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.screens.dialogs import Confirm, Pick
from gmail_tui.tui.screens.file_preview import FilePreview
from gmail_tui.tui.screens.split import SplitScreen
from gmail_tui.tui.switching import badges_for, chip
from gmail_tui.tui.tasks import in_thread

MAX_SHOWN = 500
DISTANCES = (
    ("The next 1,000 messages", 1000), ("The next 10,000 messages", 10_000), ("All the way", 10_000_000),
)
KEPT = 20  # previews
SMALL = 300 * 1024  # files up to this size are fetched to show them without asking
LABELS = {  # behind the kind of file; they have to stand out in any theme and when selected
    files.PICTURES: "#e6a8d7", files.DOCUMENTS: "#8ab4f8", files.SHEETS: "#8fd694",
    files.ARCHIVES: "#f2c572", files.CALENDAR: "#f29b8a", files.OTHER: "#b8b8c0",
}
ASIDE = (files.EMBEDDED, files.MINE)  # not part of All


def full_date(date) -> str:
    return f"{date:%b} {date.day}, {date.year}"


def some(count: int, thing: str) -> str:
    return f"{count:,} {thing}{'' if count == 1 else 's'}"


class ShelfScreen(SplitScreen):
    """Returns functions that undo what was moved to Trash."""

    DEFAULT_CSS = """
    ShelfScreen #shelf-views { height: auto; padding: 0 1; }
    ShelfScreen #shelf-status { height: 1; padding: 0 1; color: $text-muted; }
    ShelfScreen #shelf-status.busy { color: $accent; }
    """
    BINDINGS = [
        ("right,l", "turn(1)", "Next kind"),
        Binding("left,h", "turn(-1)", "Previous kind", show=False),
        ("s", "sort", "Sort"),
        ("b", "biggest", "Biggest"),
        ("v", "save", "Save"),
        ("o", "open", "Open the message"),
        ("f", "forward", "Forward"),
        ("d", "trash", "Trash"),
        ("U", "undo", "Undo"),
        Binding("space", "mark", "Mark", show=False),
        Binding("g", "group", "Group identical files", show=False),
        ("m", "further", "Look further back"),
        Binding("ctrl+r", "refresh", "Look for new files", show=False),
        ("x", "stop", "Stop looking"),
    ]

    def __init__(self, client=None) -> None:
        """Shows the files of the active account, unless given another client."""
        super().__init__()
        self.client = client or self.app.client
        self.shelves = [Shelf(c) for c in unified.members(self.client)]
        self.badges = badges_for([s.client.account for s in self.shelves])
        self.entries: list[Entry] = []
        self.piles: list[Pile] = []  # as listed
        self.counts: Counter[str] = Counter()
        self.view = ALL
        self.order = SORTS[0]
        self.grouped = True
        self.marked: set[tuple] = set()
        self.previews: dict[tuple, Preview | None] = {}  # None if it isn't on this computer
        self.gone: dict[tuple, set] = {}
        self.undos: list[Callable[[], int]] = []
        self.closing = threading.Event()
        self.stopped: threading.Event | None = None  # set while the server is being asked
        self.reading = True
        self.progress = ""
        self.coverage = ""

    def compose(self) -> ComposeResult:
        parts = super().compose()
        yield next(parts)
        yield Static(id="shelf-views", markup=False)
        yield Static(id="shelf-status", markup=False)
        yield from parts

    def on_mount(self) -> None:  # Textual also calls SplitScreen.on_mount
        self.title = "The Shelf"
        self.sub_title = "All accounts" if len(self.shelves) > 1 else self.shelves[0].client.account.email
        self.panel = self.query_one("#split-list")
        self._start()

    def on_unmount(self) -> None:
        self.closing.set()
        self.action_stop()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "stop":
            return self.stopped is not None
        if action == "undo":
            return bool(self.undos)
        return super().check_action(action, parameters)

    # --- finding files ---

    @work(exclusive=True, group="start")
    async def _start(self) -> None:
        await self._reload()
        for shelf in self.shelves:
            while await in_thread(shelf.read_saved, self.closing):
                await self._reload()
        self.reading = False
        await self._reload()

    async def _reload(self) -> None:
        found = await in_thread(lambda: [e for shelf in self.shelves for e in shelf.entries()])
        self.coverage = await in_thread(coverage, self.shelves)
        self.entries = found
        self.refill()

    @work(exclusive=True, group="pick")
    async def action_further(self) -> None:
        if self.stopped:
            self.notify("Already looking. x stops it", timeout=3)
            return
        index = await self.app.push_screen_wait(Pick(
            "Ask the server about older mail? Only the lists of files are read, not the files.",
            [label for label, _ in DISTANCES],
        ))
        if index is not None:
            self._look(DISTANCES[index][1])

    def action_refresh(self) -> None:
        if not self.stopped:
            self._look(0)

    def action_stop(self) -> None:
        if self.stopped:
            self.stopped.set()

    @work(exclusive=True, group="look")
    async def _look(self, budget: int) -> None:
        loop, before = asyncio.get_running_loop(), len(self.entries)
        stopped = self.stopped = threading.Event()
        self.progress = "Asking the server…"
        self._show_status()
        self.refresh_bindings()
        fresh = asyncio.Event()

        def show(done: int, total: int) -> None:
            self.progress = f"{bar(done, total, 12)}  {done:,} of about {total:,} messages"
            fresh.set()
            if self.is_attached:
                self._show_status()

        async def keep_up() -> None:
            while True:
                await fresh.wait()
                fresh.clear()
                await self._reload()
                await asyncio.sleep(1)

        updates = asyncio.create_task(keep_up())
        problems = []
        try:
            for shelf in self.shelves:
                try:
                    await in_thread(
                        shelf.look_back, budget, lambda *n: loop.call_soon_threadsafe(show, *n), stopped
                    )
                except Exception as error:
                    problems.append(str(error) or type(error).__name__)
        finally:
            updates.cancel()
            self.stopped = None
        await self._reload()
        self.refresh_bindings()
        if problems:
            self.notify("\n".join(problems), severity="error", timeout=8, markup=False)
        else:
            found = len(self.entries) - before
            self.notify(f"Found {some(found, 'more file')}" if found > 0 else "No more files found", timeout=4)

    # --- the list ---

    @property
    def closed(self) -> bool:
        """Work that was under way can finish after the screen has been taken apart."""
        return not (self.is_attached and self.query("#detail") and self.query("#split-detail"))

    def refill(self) -> None:
        if self.closed:
            return
        old = self.selected
        words = self.query_text.casefold().split()
        found = [e for e in self.entries if e.place not in self.gone and e.matches(words)]
        views: dict[str, list[Entry]] = {ALL: []}
        for entry in found:
            views.setdefault(entry.view, []).append(entry)
            if entry.view not in ASIDE:
                views[ALL].append(entry)
        piled = {view: pile_up(entries, self.grouped) for view, entries in views.items()}
        self.counts = Counter({view: len(piles) for view, piles in piled.items()})
        if not self.counts[self.view] and not words:
            self.view = ALL
        piles = arrange(piled.get(self.view, []), self.order)
        self.piles = piles[:MAX_SHOWN]
        self.marked &= {p.top.key for p in self.piles}
        self.largest = max((p.size for p in self.piles), default=0)
        index = self.rows.highlighted or 0
        self.rows.clear_options()
        self.rows.add_options([Option(self._row(p)) for p in self.piles] or [
            Option(Text(self._nothing(bool(words)), "dim"), disabled=True)
        ])
        if self.piles:
            keys = [p.top.key for p in self.piles]
            self.rows.highlighted = (
                keys.index(old.top.key) if old and old.top.key in keys else min(index, len(keys) - 1)
            )
        self._show_views()
        self._show_titles(len(piles), sum(p.size for p in piles))
        self._show_status()
        self._show_detail()

    def _nothing(self, searching: bool) -> str:
        if searching:
            return "Nothing matches"
        if self.reading or self.stopped:
            return "Looking…"
        if self.coverage:
            return "No files in the mail that was looked at"
        return "No files in saved mail. Press m to ask the server"

    def _row(self, pile: Pile) -> Table:
        entry, file = pile.top, pile.top.file
        many = f"×{len(pile.entries)}  " if len(pile.entries) > 1 else ""
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(width=1)
        if len(self.shelves) > 1:
            row.add_column(width=3)
        row.add_column(width=6, no_wrap=True)
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True)
        tag = Text((file.extension or "file").upper()[:4].center(6), f"bold #14141c on {LABELS[file.kind]}")
        exact = all(e.file.digest for e in pile.entries)
        about = readable_size(pile.size) if exact else f"~{readable_size(pile.size)}"
        if self.order == "biggest":
            right = Text(bar(pile.size, self.largest, 10))
            detail = f"{entry.sender} · {full_date(entry.date)}"
        else:
            right, detail = Text(full_date(entry.date), "dim"), entry.sender
        badge = [chip(self.badges[entry.account])] if len(self.shelves) > 1 else []
        row.add_row(
            "✓" if entry.key in self.marked else "", *badge, tag, Text(file.name),
            Text.assemble((many, "bold"), about, justify="right"),
        )
        row.add_row("", *([""] if badge else []), "", Text(detail, "dim"), right)
        return row

    def _show_views(self) -> None:
        text = Text()
        for view in VIEWS:
            if view == ALL or self.counts[view] or view == self.view:
                style = Style(
                    bold=view == self.view, reverse=view == self.view, dim=view != self.view,
                    meta={"@click": f"screen.view('{view}')"},
                )
                text.append(f" {view} {self.counts[view]:,} ".replace(" ", "\u00a0"), style)
                text.append(" ")
        self.query_one("#shelf-views", Static).update(text)

    def _show_titles(self, count: int, size: int) -> None:
        name = {"newest": "Newest first", "biggest": "Biggest first", "name": "By name"}[self.order]
        self.panel.border_title = Text(f"{name} · {some(count, 'file')}, {readable_size(size)}").markup
        if self.marked:
            self.panel.border_subtitle = f"{len(self.marked)} marked · Esc: clear"
        else:
            hidden = count - len(self.piles)
            self.panel.border_subtitle = f"{hidden:,} more, type / to narrow it down" if hidden else ""

    def _show_status(self) -> None:
        if self.closed:
            return
        status = self.query_one("#shelf-status", Static)
        status.set_class(self.stopped is not None, "busy")
        if self.stopped:
            status.update(f"{self.progress} · {'stopping…' if self.stopped.is_set() else 'x stops'}")
        elif self.reading:
            status.update("Reading saved mail…")
        else:
            seen = self.coverage or "Only saved mail so far"
            done = self.coverage.startswith("Looked at all") and "Not every" not in self.coverage
            status.update(f"{seen} · {'Ctrl+R: look for new files' if done else 'm: look further back'}")

    def action_view(self, view: str) -> None:
        self.view = view
        self.rows.highlighted = None
        self.refill()

    def action_turn(self, step: int) -> None:
        there = [v for v in VIEWS if v == ALL or self.counts[v] or v == self.view]
        self.action_view(there[(there.index(self.view) + step) % len(there)])

    def action_sort(self) -> None:
        self.order = SORTS[(SORTS.index(self.order) + 1) % len(SORTS)]
        self.rows.highlighted = None
        self.refill()

    def action_biggest(self) -> None:
        self.order = SORTS[0] if self.order == "biggest" else "biggest"
        self.rows.highlighted = None
        self.refill()

    def action_group(self) -> None:
        self.grouped = not self.grouped
        self.refill()
        self.notify("Identical files are together" if self.grouped else "Every copy is listed", timeout=3)

    @property
    def selected(self) -> Pile | None:
        index = self.rows.highlighted
        return self.piles[index] if index is not None and index < len(self.piles) else None

    def _chosen(self) -> list[Pile]:
        """The marked files, or the highlighted one."""
        if self.marked:
            return [p for p in self.piles if p.top.key in self.marked]
        return [self.selected] if self.selected else []

    def action_mark(self) -> None:
        if pile := self.selected:
            self.marked ^= {pile.top.key}
            self.rows.replace_option_prompt_at_index(self.rows.highlighted, self._row(pile))
            if pile is not self.piles[-1]:
                self.rows.action_cursor_down()
            self.refill()

    def action_back(self) -> None:
        if self.query_one("#find").has_class("open") or self.focused is self.query_one("#split-detail"):
            super().action_back()
        elif self.marked:
            self.marked.clear()
            self.refill()
        else:
            self.dismiss(self.undos)

    # --- details ---

    def on_option_list_option_highlighted(self) -> None:
        self._show_detail()

    def on_resize(self) -> None:
        if self.piles:
            self.call_after_refresh(self._show_detail)

    def _shelf_of(self, entry: Entry) -> Shelf:
        return next(s for s in self.shelves if s.client is entry.client)

    def _facts(self, pile: Pile) -> list[tuple[str, str]]:
        entry, message = pile.top, pile.top.message
        facts = [("To", message.to) if entry.mine else ("From", message.sender)]
        if len(self.shelves) > 1:
            facts.append(("Account", entry.account))
        facts += [("Subject", message.subject or "(no subject)"), ("Date", full_date(entry.date))]
        if len(pile.entries) > 1:
            others = [f"{e.sender}, {full_date(e.date)}" for e in pile.entries[1:6]]
            if len(pile.entries) > 6:
                others.append(f"and {len(pile.entries) - 6} more")
            facts.append(("Also from", "\n".join(others)))
            if not pile.certain:
                facts.append(("", "They have the same name and size. The contents weren't compared."))
        return facts

    @work(exclusive=True, group="detail")
    async def _show_detail(self) -> None:
        if self.closed:
            return
        pile, detail = self.selected, self.query_one("#detail", Static)
        if not pile:
            detail.update("")
            return
        entry, file = pile.top, pile.top.file
        if entry.key not in self.previews:
            self._paint_detail(pile, None, [])
            await asyncio.sleep(0.1)  # someone may be scrolling past
            shown = await in_thread(self._look_inside, entry)
            if shown is None and file.size <= SMALL and not is_offline(entry.client):
                self._paint_detail(pile, None, [Text("Getting it…", "dim italic")])
                await asyncio.sleep(0.3)
                try:
                    await in_thread(self._get, entry)
                    shown = await in_thread(self._look_inside, entry)
                except Exception:
                    pass  # Enter tries again, and says what's wrong
            self.previews = dict([*self.previews.items()][-KEPT:]) | {entry.key: shown}
        shown = self.previews[entry.key]
        if shown:
            self._paint_detail(pile, shown, [])
            return
        parts = []
        if found := sniff.warnings(file.name, None):
            parts += [warning_text(found, self.app), Text()]
        parts.append(Text("It isn't on this computer yet. Enter gets it and shows it.", "dim italic"))
        self._paint_detail(pile, None, parts)

    def _look_inside(self, entry: Entry) -> Preview | None:
        data = self._shelf_of(entry).saved_content(entry)
        return None if data is None else preview(entry.file.name, entry.file.content_type, data)

    def _paint_detail(self, pile: Pile, shown: Preview | None, parts: list) -> None:
        if self.closed:
            return
        file, box = pile.top.file, self.query_one("#split-detail")
        size = readable_size(file.size) if file.digest else f"about {readable_size(file.size)}"
        what = [shown.label if shown and shown.label else file.kind.removesuffix("s").lower(), size]
        if shown:
            what += [value for name, value in shown.facts if name in ("Pixels", "Holds")]
        about = " · ".join(what)
        facts = fact_table(self._facts(pile))
        if shown:
            height = max(8, box.content_size.height - facts.row_count - 6)
            parts = draw(shown, self.app, max(10, box.content_size.width - 2), height)
        self.query_one("#detail", Static).update(Group(
            Text(file.name, "bold"), Text(about[:1].upper() + about[1:], "dim"), Text(), facts, Text(), *parts
        ))

    # --- doing something ---

    def _get(self, entry: Entry) -> Attachment:
        """The file itself, from saved mail or else the server. Runs in a thread."""
        data = self._shelf_of(entry).content(entry)
        return Attachment(entry.file.name, entry.file.content_type, data)

    @on(OptionList.OptionSelected, "#rows")
    def _look_at(self) -> None:
        self._show_large()

    @work(exclusive=True, group="pick")
    async def _show_large(self) -> None:
        if not (pile := self.selected):
            return
        entry = pile.top
        answer = await self.app.push_screen_wait(FilePreview(
            entry.file.name, lambda: self._get(entry), entry.client, entry.message.sender,
            f"Getting {readable_size(entry.file.size)}…", self._facts(pile),
        ))
        self.previews.pop(entry.key, None)  # it may be on this computer now
        self._show_detail()
        if answer == "open":
            self._open_message(entry)
        elif answer == "forward":
            self._forward([pile])

    @work(exclusive=True, group="get")
    async def action_save(self) -> None:
        if not (piles := self._chosen()):
            return
        def tell(number: int) -> None:
            if len(piles) > 1:
                self.panel.border_subtitle = f"Saving {number} of {len(piles)}…"

        if await save_files(self.app, [lambda p=p: self._get(p.top) for p in piles], tell):
            self.marked.clear()
        self.refill()

    def action_forward(self) -> None:
        if piles := self._chosen():
            self._forward(piles)

    @work(exclusive=True, group="get")
    async def _forward(self, piles: list[Pile]) -> None:
        # The sizes can be estimates, so it's checked again with the real ones.
        if too_large(self.app, round(sum(p.top.file.size for p in piles) * 0.95)):
            return
        items = []
        try:
            for number, pile in enumerate(piles, 1):
                self.panel.border_subtitle = f"Getting {number} of {len(piles)}…"
                items.append(await in_thread(self._get, pile.top))
        except Exception as error:
            self._error(str(error) or type(error).__name__)
            return
        finally:
            self.refill()
        owners = {p.top.account: p.top.client.account for p in piles}
        account = next(iter(owners.values())) if len(owners) == 1 else self.app.account
        if forward_files(self.app, items, account):
            self.marked.clear()

    def _error(self, text: str) -> None:
        self.notify(text, severity="error", timeout=8, markup=False)

    @work(exclusive=True, group="pick")
    async def action_open(self) -> None:
        if not (pile := self.selected):
            return
        index = 0
        if len(pile.entries) > 1:
            index = await self.app.push_screen_wait(Pick(
                "It came in several messages",
                [f"{full_date(e.date)}  {e.sender}: {e.message.subject}" for e in pile.entries],
            ))
        if index is not None:
            self._open_message(pile.entries[index])

    @work(exclusive=True, group="open")
    async def _open_message(self, entry: Entry) -> None:
        from gmail_tui.tui.screens.search import ResultScreen

        message, folder = entry.message, entry.folder
        hit = Hit(folder.name, folder.label, folder.role, message, message.sender, message.to, message.subject)
        thread = await in_thread(entry.client.saved_conversation, hit)
        self.app.push_screen(ResultScreen(hit, thread, entry.client))

    def on_screen_resume(self) -> None:
        if not self.reading:
            self._catch_up()

    @work(exclusive=True, group="catch-up")
    async def _catch_up(self) -> None:
        """The message may have been moved while it was open."""
        await self._reload()

    # --- trash ---

    @work(exclusive=True, group="pick")
    async def action_trash(self) -> None:
        piles = self._chosen()
        if not piles:
            return
        entries = [e for p in piles for e in p.entries]
        chosen = list({e.place: e for e in entries}.values())
        name = " or ".join(dict.fromkeys(e.client.account.provider.name for e in chosen))
        ending = (
            "The whole message goes, with its text and any other files in it.\n"
            f"You can get it back until {name} empties the Trash."
        )
        starred = sum(e.message.starred for e in chosen)
        if starred:
            ending = f"{some(starred, 'starred message')} would go too.\n\n{ending}"
        listed = "\n".join(
            f"    {full_date(e.date)}  {e.sender}: {e.message.subject or '(no subject)'}"[:90] for e in chosen[:8]
        ) + (f"\n    and {len(chosen) - 8} more" if len(chosen) > 8 else "")
        if len(piles) == 1 and len(chosen) > 1:
            unsure = "" if piles[0].certain else "Their contents weren't compared, only the names and sizes.\n\n"
            answer = await self.app.push_screen_wait(Choice(
                f"{piles[0].top.file.name} is in {len(chosen)} messages:\n\n{listed}\n\n{unsure}{ending}",
                ("cancel", "Cancel"), ("older", "Trash all but the newest"), ("all", f"Trash all {len(chosen)}"),
            ))
            if answer not in ("older", "all"):
                return
            if answer == "older":
                chosen = [e for e in chosen if e.place != piles[0].top.place]
        elif not await self.app.push_screen_wait(Confirm(
            f"Move {some(len(chosen), 'message')} to Trash?\n\n{listed}\n\n{ending}", "Move to Trash",
        )):
            return
        self.marked.clear()
        self.undos.append(self._move(chosen))
        self.notify(
            f"Moved {some(len(chosen), 'message')} to Trash. U to undo", timeout=max(2, changes.HOLD_SECONDS)
        )
        self.refresh_bindings()

    def _move(self, chosen: list[Entry]) -> Callable[[], int]:
        """Send the moves after a delay. Returns a function that takes them back."""
        app, sent = self.app, []

        def put_back(entry: Entry, back: Callable[[], None]) -> None:
            back()
            self.gone.pop(entry.place, None)
            if self.is_attached:
                self._catch_up()

        for entry in chosen:
            back = self._shelf_of(entry).drop([entry])
            self.gone[entry.place] = set(entry.copies)
            message = entry.message
            change = Change(
                # Without a conversation key only this message goes.
                entry.client.move, (entry.folder.name, [message.uid], "", "trash"),
                thread=Thread(message.thread_key, [message]),
            )

            def failed(entry=entry, back=back, change=change) -> None:
                from gmail_tui.tui.screens.inbox import MailScreen

                put_back(entry, back)
                for screen in app.screen_stack:
                    if isinstance(screen, MailScreen):
                        screen.not_moved(change)

            change.failed = failed
            sent.append((app.changes.add(change, changes.HOLD_SECONDS), entry, back))
        self.refill()

        def undo() -> int:
            taken = [(entry, back) for change, entry, back in sent if app.changes.cancel(change)]
            for entry, back in taken:
                put_back(entry, back)
            return len(taken)

        return undo

    def action_undo(self) -> None:
        if not self.undos:
            return
        if restored := self.undos.pop()():
            self.notify("Undone" if restored == 1 else f"Undone for {restored} messages", timeout=2)
        else:
            self.undos.clear()
            self.notify("Too late to undo: the change has been sent. The mail is in Trash.", timeout=6)
        self.refresh_bindings()
