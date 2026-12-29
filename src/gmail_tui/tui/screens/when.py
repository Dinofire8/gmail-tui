from datetime import datetime

from rich.table import Table
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui.when import away, exact, parse_when


class WhenScreen(ModalScreen[datetime | None]):
    """Pick a time from a list or type one. The exact time shows before you confirm."""

    BINDINGS = [
        ("escape", "dismiss(None)", "Cancel"),
        ("down", "move(1)", "Down"),
        ("up", "move(-1)", "Up"),
    ]

    def __init__(
        self, title: str, choices: list[tuple[str, datetime]],
        note: str = "It's hidden in this app only. Your phone and the website still show it.",
    ) -> None:
        super().__init__()
        self.heading = title
        self.choices = choices
        self.note = note

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, markup=False)
            yield Input(placeholder="Pick below, or type: fri 3pm, 2h, jan 5", id="when")
            yield Static(id="when-preview", markup=False)
            yield OptionList(*(Option(self._row(*choice)) for choice in self.choices), id="choices")
            yield Static(self.note, id="when-note", markup=False)

    @staticmethod
    def _row(label: str, when: datetime) -> Table:
        row = Table.grid(expand=True)
        row.add_column(ratio=1)
        row.add_column(justify="right")
        row.add_row(label, exact(when))
        return row

    def on_mount(self) -> None:
        self.query_one("#choices", OptionList).highlighted = 0
        self.query_one("#choices").can_focus = False
        self.query_one("#when").focus()
        self._preview()

    def _chosen(self) -> datetime:
        text = self.query_one("#when", Input).value.strip()
        if text:
            return parse_when(text)
        return self.choices[self.query_one("#choices", OptionList).highlighted or 0][1]

    @on(Input.Changed)
    @on(OptionList.OptionHighlighted)
    def _preview(self) -> None:
        preview = self.query_one("#when-preview", Static)
        try:
            when = self._chosen()
            preview.update(f"→ {exact(when)} · {away(when)}")
        except ValueError as error:
            preview.update(str(error))
        self.query_one("#choices").set_class(bool(self.query_one("#when", Input).value.strip()), "off")

    def action_move(self, step: int) -> None:
        self.query_one("#when", Input).value = ""
        options = self.query_one("#choices", OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    @on(Input.Submitted)
    def _submitted(self) -> None:
        try:
            self.dismiss(self._chosen())
        except ValueError as error:
            self.notify(str(error), severity="warning", markup=False)

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.choices[event.option_index][1])
