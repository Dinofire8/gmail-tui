"""The part of Settings where each account gets its color."""

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Label, Select, Static

from gmail_tui import accents
from gmail_tui.accounts import Account
from gmail_tui.tui.switching import by_name, chip

AUTOMATIC = ""


class AccountColors(Vertical):
    DEFAULT_CSS = """
    AccountColors { height: auto; }
    AccountColors .account-chip { width: 5; padding: 1 1 0 1; }
    #settings AccountColors .field Label { width: 34; }
    """

    def __init__(self, found: list[Account]) -> None:
        super().__init__()
        self.emails = [a.email for a in by_name(found)]
        self.chosen = accents.load()

    def compose(self) -> ComposeResult:
        yield Static("Account colors", classes="section")
        badges = accents.badges(self.emails, self.chosen)
        for index, email in enumerate(self.emails):
            colors = [("Automatic", AUTOMATIC)]
            colors += [(Text.assemble(("██ ", color), name), color) for name, color in accents.PALETTE.items()]
            color = self.chosen.get(email, AUTOMATIC)
            if color not in [value for _, value in colors]:
                colors.append((Text.assemble(("██ ", color), color), color))  # set by hand
            with Horizontal(classes="field"):
                yield Static(chip(badges[email]), classes="account-chip")
                yield Label(email, markup=False)
                yield Select(colors, value=color, allow_blank=False, id=f"accent-{index}")

    def values(self) -> dict[str, str]:
        return {
            email: color for index, email in enumerate(self.emails)
            if (color := self.query_one(f"#accent-{index}", Select).value) != AUTOMATIC
        }

    @on(Select.Changed)
    def _show_chips(self) -> None:
        badges = accents.badges(self.emails, self.values())
        for email, widget in zip(self.emails, self.query(".account-chip").results(Static)):
            widget.update(chip(badges[email]))

    def save(self) -> None:
        # Colors of accounts that aren't listed here are kept.
        others = {email: c for email, c in accents.load().items() if email not in self.emails}
        if (colors := others | self.values()) != accents.load():
            accents.save(colors)
