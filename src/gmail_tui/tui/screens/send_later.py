from datetime import datetime

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static

from gmail_tui.schedule import HELP, describe, parse_when, span

IDEAS = ("in 1 hour", "this evening", "tomorrow 8am", "tomorrow afternoon", "next Monday 9:00")


class SendLater(ModalScreen[datetime | None]):
    """Ask when to send, showing the exact time before it's chosen."""

    BINDINGS = [("escape", "dismiss(None)", "Cancel")]
    DEFAULT_CSS = """
    SendLater #when-preview { margin: 1 0; height: auto; }
    SendLater #when-note { color: $text-muted; margin-top: 1; }
    """

    def compose(self) -> ComposeResult:
        now = datetime.now()
        self.ideas = []
        for text in IDEAS:
            try:
                self.ideas.append((text, parse_when(text, now)))
            except ValueError:
                pass  # this evening has passed
        width = max(len(text) for text, _ in self.ideas)
        with Vertical(classes="dialog"):
            yield Label("Send later")
            yield Input(placeholder="tomorrow 8am", id="when")
            yield Static(id="when-preview", markup=False)
            yield OptionList(*(
                Content(f"{text[0].upper() + text[1:]:<{width}}   {when:%a %b} {when.day}, {when:%H:%M}")
                for text, when in self.ideas
            ))
            yield Static(
                "It's sent only while gmail-tui is running. If it's closed then, "
                "the message goes out the next time you open it.",
                id="when-note",
            )

    def on_mount(self) -> None:
        self._preview("")

    @on(Input.Changed, "#when")
    def _typed(self, event: Input.Changed) -> None:
        self._preview(event.value)

    def _preview(self, text: str) -> datetime | None:
        preview = self.query_one("#when-preview", Static)
        when = None
        if not text.strip():
            preview.update(HELP)
        else:
            try:
                when = parse_when(text)
                left = when.timestamp() - datetime.now().timestamp()
                preview.update(f"→ {describe(when)}\n   in {span(left)}")
            except ValueError as error:
                preview.update(f"{error}\n")
        preview.set_class(bool(text.strip()) and when is None, "error")
        return when

    @on(Input.Submitted, "#when")
    def _submitted(self, event: Input.Submitted) -> None:
        if when := self._preview(event.value):
            self.dismiss(when)

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.ideas[event.option_index][1])
