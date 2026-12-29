"""A short tour after the first login."""

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from gmail_tui import config, omarchy
from gmail_tui.tui.keys import key_for


def _marker():
    return config.CONFIG_DIR / "welcomed"


def is_due() -> bool:
    return not _marker().exists()


def remember() -> None:
    try:
        _marker().parent.mkdir(parents=True, exist_ok=True)
        _marker().touch()
    except OSError:
        pass  # it will just be shown again


ENVELOPE = r"""
 ┌─────────────┐
 │╲           ╱│
 │ ╲_       _╱ │
 │   ╲_ ♥ _╱   │
 │     ╲_╱     │
 └─────────────┘"""


def cards(app) -> list[tuple[str, str, list[tuple[str, str]]]]:
    """(title, text, keys with what they do), with the keys as they are now."""

    def key(name: str) -> str:
        return key_for(app, name)

    follow = " It can follow your Omarchy theme too." if omarchy.available() else ""
    return [
        ("You're in", "Your mail, without the browser. Here's what helps on the first day. It takes "
         "about half a minute, and Esc skips it.", []),
        ("Getting around", "Everything works from the keyboard. The mouse works too.", [
            (f"{key('mail.down')} {key('mail.up')}", "down and up the list"),
            ("Enter", "open a conversation"),
            ("Tab", "between the list and the message"),
            (key("mail.back"), "back, from anywhere"),
        ]),
        ("Clearing the pile", "The four keys that empty an inbox:", [
            (key("mail.archive"), "archive, when it's done"),
            (key("mail.reply"), "reply, when it isn't"),
            (key("mail.star"), "star, when it can wait"),
            (key("mail.unsubscribe"), "unsubscribe, when it never should have come"),
        ]),
        ("Second thoughts", "A sent message waits a few seconds before it goes.", [
            (key("app.undo-send"), "take it back and keep editing"),
            (key("compose.send-later"), "pick a better time, while writing"),
            (key("home.drafts"), "drafts, which save themselves"),
        ]),
        ("If you only remember two keys", "Every action can be found with the first, "
         "and every key changed with the second.", [
             (key("app.commands"), "find anything by typing a bit of its name"),
             (key("app.all-keys"), "see all keys, and pick your own"),
         ]),
        ("Make it yours", f"Settings has color schemes, your name and a signature.{follow} "
         "That's all. Go and read your mail.", []),
    ]


class WelcomeScreen(ModalScreen[None]):
    CSS = """
    #welcome { width: 66; max-width: 95%; height: auto; border: round $accent; background: $surface; padding: 1 3; }
    #welcome-card { height: 13; }
    #welcome-dots { width: 1fr; padding: 1 0; color: $accent; }
    #welcome .buttons { margin-top: 1; }
    #welcome .buttons Button { margin: 0 0 0 2; }
    """
    BINDINGS = [
        ("escape", "dismiss(None)", "Skip"),
        ("right,l,j,space", "turn(1)", "Next"),
        ("left,h,k", "turn(-1)", "Back"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.page = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="welcome"):
            yield Static(id="welcome-card")
            with Horizontal(classes="buttons"):
                yield Static(id="welcome-dots")
                yield Button("Skip", id="welcome-skip")
                yield Button("Next", id="welcome-next", variant="primary")

    def on_mount(self) -> None:
        remember()
        self.cards = cards(self.app)
        self.query_one("#welcome-next").focus()
        self._show()

    def _show(self) -> None:
        title, text, rows = self.cards[self.page]
        accent = self.app.theme_variables["accent"]
        card = Text()
        card.append(f"{title}\n\n", f"bold {accent}")
        card.append(f"{text}\n")
        if not self.page:
            card.append(ENVELOPE, accent)
        for keys, meaning in rows:
            card.append(f"\n{keys:>8}", "bold")
            card.append(f"   {meaning}")
        self.query_one("#welcome-card", Static).update(card)
        last = self.page == len(self.cards) - 1
        self.query_one("#welcome-dots", Static).update(
            " ".join("●" if i == self.page else "○" for i in range(len(self.cards)))
        )
        self.query_one("#welcome-skip").display = not last
        self.query_one("#welcome-next", Button).label = "Start" if last else "Next"

    def action_turn(self, step: int) -> None:
        if self.page + step >= len(self.cards):
            self.dismiss(None)
        else:
            self.page = max(0, self.page + step)
            self._show()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "welcome-next":
            self.action_turn(1)
        else:
            self.dismiss(None)
