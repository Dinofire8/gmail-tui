from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label


class Choice(ModalScreen[str | None]):
    """Ask a question with several answers; returns the chosen key, or None."""

    BINDINGS = [
        ("escape", "dismiss(None)", "Cancel"),
        ("left", "app.focus_previous", "Previous"),
        ("right", "app.focus_next", "Next"),
    ]

    def __init__(self, question: str, *answers: tuple[str, str]) -> None:
        """Answers are (key, label). The first is the safe one and has the focus."""
        super().__init__()
        self.question = question
        self.answers = answers

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.question, markup=False)
            with Horizontal(classes="buttons"):
                for index, (key, label) in enumerate(self.answers):
                    yield Button(label, id=key, variant="default" if index else "primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)
