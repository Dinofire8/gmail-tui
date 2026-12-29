"""Every key in the app, and a way to change them."""

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Key
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Header, Input, Label, OptionList
from textual.widgets.option_list import Option

from gmail_tui.config import load_config, save_config
from gmail_tui.tui import keys
from gmail_tui.tui.keys import Entry


def key_row(entry: Entry) -> Table:
    row = Table.grid(expand=True, padding=(0, 2, 0, 0))
    row.add_column(width=16, justify="right", no_wrap=True)
    row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    row.add_column(justify="right", no_wrap=True)
    changed = entry.keys != entry.default
    row.add_row(
        Text(keys.shown_keys(entry), "bold"), Text(entry.description),
        Text(("changed · " if changed else "") + entry.id, "dim"),
    )
    return row


class PressKey(ModalScreen[str | None]):
    """Waits for a key. Returns it, "" for the default, or None."""

    def __init__(self, entry: Entry) -> None:
        super().__init__()
        self.entry = entry
        self.warned = ""

    def compose(self) -> ComposeResult:
        default = " ".join(keys.shown(k) for k in self.entry.default)
        with Vertical(classes="dialog"):
            yield Label(f"Press the new key for “{self.entry.description}”", markup=False)
            yield Label("", id="press-warning", markup=False)
            yield Label(f"Delete: back to {default}   Esc: cancel", markup=False)

    def on_key(self, event: Key) -> None:
        event.stop()
        event.prevent_default()
        warning = self.query_one("#press-warning", Label)
        if event.key == "escape":
            self.dismiss(None)
        elif event.key == "delete":
            self.dismiss("")
        elif event.key in keys.FIXED:
            warning.update(f"{keys.shown(event.key)} is needed for moving around. Choose another.")
        elif (taken := keys.clashing(self.app, self.entry.id, event.key)) and self.warned != event.key:
            self.warned = event.key
            names = " and ".join(f"“{e.description}”" for e in taken)
            warning.update(f"{keys.shown(event.key)} is already {names}. Press it again to use it anyway.")
        else:
            self.dismiss(event.key)


class CheatSheetScreen(Screen):
    CSS = """
    #sheet { height: 1fr; border: round $accent; }
    #sheet-find { display: none; }
    #sheet-find.open { display: block; }
    #sheet-rows, #sheet-rows:focus { height: 1fr; border: none; padding: 0 1; background: transparent; }
    #sheet-rows > .option-list--option-highlighted {
        background: $secondary; color: $foreground; text-style: none;
    }
    #sheet-rows > .option-list--option-disabled { color: $accent; text-style: bold; }
    """
    BINDINGS = [
        ("escape", "back", "Back"),
        Binding("question_mark", "close_sheet", "Close", show=False),
        ("slash", "find", "Search"),
        ("e", "change", "Change key"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]

    def __init__(self, section: str = "") -> None:
        super().__init__()
        self.section = section  # shown first
        self.entries: list[Entry | None] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="sheet"):
            yield Input(placeholder="Search keys and actions", id="sheet-find")
            yield OptionList(id="sheet-rows")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "Keys"
        self.rows = self.query_one("#sheet-rows", OptionList)
        self.rows.focus()
        self._fill()

    @on(Input.Changed, "#sheet-find")
    def _fill(self) -> None:
        wanted = self.query_one("#sheet-find", Input).value.lower().split()
        before = self._current()
        rows, self.entries = [], []
        groups = [g for g in keys.catalog(self.app) if g.section == self.section or not g.modal]
        groups.sort(key=lambda g: (g.section != self.section, g.section != keys.EVERYWHERE))
        for group in groups:
            found = [
                e for e in group.entries
                if all(w in f"{group.title} {e.description} {e.id} {keys.shown_keys(e)}".lower() for w in wanted)
            ]
            if not found:
                continue
            gap = "\n" if rows else ""
            rows.append(Option(Text(gap + group.title), disabled=True))
            rows += [Option(key_row(e)) for e in found]
            self.entries += [None, *found]
        self.rows.clear_options()
        self.rows.add_options(rows or [Option("No key does that", disabled=True)])
        if self.entries:
            ids = [e.id if e else None for e in self.entries]
            self.rows.highlighted = ids.index(before.id) if before and before.id in ids else 1
            if self.rows.highlighted == 1:
                self.rows.scroll_home(animate=False)

    def _current(self) -> Entry | None:
        index = self.rows.highlighted
        return self.entries[index] if index is not None and index < len(self.entries) else None

    @on(Input.Submitted, "#sheet-find")
    def _found(self) -> None:
        self.rows.focus()

    def action_find(self) -> None:
        box = self.query_one("#sheet-find")
        box.add_class("open")
        box.focus()

    def action_back(self) -> None:
        box = self.query_one("#sheet-find", Input)
        if box.has_class("open"):
            box.remove_class("open")
            box.value = ""
            self.rows.focus()
        else:
            self.dismiss()

    def action_close_sheet(self) -> None:
        self.dismiss()

    def action_step(self, step: int) -> None:
        self.rows.action_cursor_down() if step > 0 else self.rows.action_cursor_up()

    @on(OptionList.OptionSelected, "#sheet-rows")
    @work(exclusive=True)
    async def action_change(self) -> None:
        entry = self._current()
        if entry is None:
            return
        key = await self.app.push_screen_wait(PressKey(entry))
        if key is None:
            return
        chosen = {n: k for n, k in load_config()[0]["keys"].items() if n != entry.id}
        if key and (key,) != entry.default:
            chosen[entry.id] = key
        try:
            save_config({"keys": chosen})
        except OSError as error:
            self.notify(f"Couldn't save: {error}", severity="error", markup=False)
            return
        self.app.cfg["keys"] = chosen
        self.app.set_keymap(chosen)
        self._fill()
