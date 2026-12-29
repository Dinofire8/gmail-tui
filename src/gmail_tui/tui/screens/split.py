from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, OptionList, Static

MAX_ROWS = 300


class SplitScreen(Screen):
    """A list on the left, with details of the highlighted row on the right."""

    DEFAULT_CSS = """
    SplitScreen #split { height: 1fr; }
    SplitScreen #split-list { width: 45%; border: round $border 50%; }
    SplitScreen #split-detail { width: 55%; border: round $border 50%; padding: 0 1; }
    SplitScreen #split-list:focus-within, SplitScreen #split-detail:focus { border: round $accent; }
    SplitScreen OptionList, SplitScreen OptionList:focus { height: 1fr; border: none; padding: 0; background: transparent; }
    SplitScreen OptionList > .option-list--option { padding: 0 1; }
    SplitScreen OptionList > .option-list--option-highlighted {
        background: $secondary; color: $foreground; text-style: none;
    }
    SplitScreen #detail { height: auto; }
    SplitScreen #find { display: none; }
    SplitScreen #find.open { display: block; }
    SplitScreen.-narrow #split { layout: vertical; }
    SplitScreen.-narrow #split-list { width: 100%; height: 1fr; }
    SplitScreen.-narrow #split-detail { width: 100%; height: 14; }
    """
    BINDINGS = [
        ("escape", "back", "Back"),
        ("slash", "find", "Search"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="split"):
            with Vertical(id="split-list"):
                yield Input(placeholder="Search", id="find")
                yield OptionList(id="rows")
            with VerticalScroll(id="split-detail"):
                yield Static(id="detail", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.rows = self.query_one("#rows", OptionList)
        self.rows.focus()

    def refill(self) -> None:
        """Rebuild the list for the current search."""
        raise NotImplementedError

    def on_input_changed(self) -> None:
        self.refill()

    def on_input_submitted(self) -> None:
        self.rows.focus()

    @property
    def query_text(self) -> str:
        return self.query_one("#find", Input).value.strip()

    def action_find(self) -> None:
        self.query_one("#find").add_class("open")
        self.query_one("#find").focus()

    def action_back(self) -> None:
        find = self.query_one("#find", Input)
        if find.has_class("open"):
            find.remove_class("open")
            find.value = ""
            self.rows.focus()
        elif self.focused is self.query_one("#split-detail"):
            self.rows.focus()
        else:
            self.app.pop_screen()

    def action_step(self, step: int) -> None:
        detail = self.query_one("#split-detail")
        if self.focused is detail:
            detail.scroll_relative(y=3 * step, animate=False)
        elif step > 0:
            self.rows.action_cursor_down()
        else:
            self.rows.action_cursor_up()
