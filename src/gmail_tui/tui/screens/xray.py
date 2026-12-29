import re
import webbrowser

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Label, Static

from gmail_tui import links as web
from gmail_tui.models import Email
from gmail_tui.reader import COLORS, LIGHT_COLORS
from gmail_tui.safety import NOTHING, Report


def palette(app: App) -> dict[str, str]:
    """Theme colors as Rich can use them."""
    theme = app.current_theme
    # A theme without its own warning color would fall back to its main one.
    plain = COLORS if theme.dark else LIGHT_COLORS
    found = {
        "accent": app.theme_variables.get("text-accent", ""),
        "warning": theme.warning or "", "code": theme.success or "",
    }
    return {
        name: value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else plain[name]
        for name, value in found.items()
    }


class XrayScreen(ModalScreen[None]):
    """Everything the safety check found in one message, in plain words."""

    BINDINGS = [
        ("escape,X,q", "dismiss", "Close"),
        Binding("j", "scroll_text(1)", "Down", show=False),
        Binding("k", "scroll_text(-1)", "Up", show=False),
    ]

    def __init__(self, email: Email, report: Report) -> None:
        super().__init__()
        self.email = email
        self.report = report

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="xray") as box:
            box.border_title = "X-ray"
            box.border_subtitle = "Esc closes"
            with VerticalScroll():
                yield Static(self._text(), id="xray-text", markup=False)

    def on_mount(self) -> None:
        self.query_one(VerticalScroll).focus()

    def action_scroll_text(self, step: int) -> None:
        self.query_one(VerticalScroll).scroll_relative(y=3 * step, animate=False)

    def _text(self) -> Text:
        report, colors = self.report, palette(self.app)
        warning, accent = colors["warning"], colors["accent"]
        text = Text()
        text.append(f"{self.email.subject or '(no subject)'}\n", "bold")
        text.append(f"{self.email.sender}\n\n", "dim")
        if report.notable:
            text.append("Worth a second look\n", f"bold {warning}")
        else:
            text.append(f"{NOTHING}\n", "bold")
            text.append("That isn't a promise. If something feels off, trust that.\n", "dim")
        text.append("\n")
        for finding in report.notable:
            text.append("⚠ ", warning)
            text.append(f"{finding.title}\n", "bold")
            text.append(f"{finding.detail}\n\n")
        others = [f for f in report.findings if not f.notable]
        if others:
            text.append("Also checked\n", f"bold {accent}")
            for finding in others:
                text.append(f"\n{finding.title}\n", "bold")
                text.append(f"{finding.detail}\n", "dim")
            text.append("\n")
        text.append("Trackers\n", f"bold {accent}")
        for line in self._trackers():
            text.append(f"{line}\n")
        if report.sites:
            text.append("\nWhere the links go\n", f"bold {accent}")
            for site, count in report.sites[:15]:
                text.append(f"{site}")
                text.append(f"  {count} links\n" if count > 1 else "\n", "dim")
            if len(report.sites) > 15:
                text.append(f"and {len(report.sites) - 15} more sites\n", "dim")
        text.rstrip()
        return text

    def _trackers(self) -> list[str]:
        count, clicks = self.report.trackers, self.report.tracked_links
        lines = [
            f"{count} tracker{'s' * (count != 1)} blocked. Hidden images would have told the sender "
            "you opened this, but images never load here." if count else "No tracking images found.",
        ]
        if clicks:
            lines.append(
                f"{clicks} link{'s' * (clicks != 1)} tell{'s' * (clicks == 1)} the sender when you click. "
                "Opening one still does that."
            )
        if any(web.strip_tracking(url)[1] for _, url in self.email.links):
            lines.append("Known tracking codes are removed from links when you open them.")
        return lines


class LinkScreen(ModalScreen[None]):
    """Type a link's number, see where it really goes, then open it."""

    BINDINGS = [
        ("escape", "dismiss", "Cancel"),
        Binding("ctrl+y", "copy_link", "Copy address"),
    ]

    def __init__(self, links: list[tuple[str, str]], number: int, misleading: dict[str, str]) -> None:
        super().__init__()
        self.links = links
        self.number = number
        self.misleading = misleading

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="link-box") as box:
            box.border_title = "Open link"
            yield Input(
                str(self.number), type="integer", max_length=5, id="link-number", select_on_focus=False
            )
            yield Static(id="link-detail", markup=False)
            yield Label("Enter opens it, Ctrl+Y copies the address, Esc cancels.")

    def on_mount(self) -> None:
        self._show()

    def on_input_changed(self) -> None:
        self._show()

    def _chosen(self) -> tuple[str, str] | None:
        value = self.query_one("#link-number", Input).value
        number = int(value) if value.isascii() and value.isdigit() else 0
        return self.links[number - 1] if 0 < number <= len(self.links) else None

    def _show(self) -> None:
        detail = self.query_one("#link-detail", Static)
        chosen = self._chosen()
        if not chosen:
            detail.update(f"There are {len(self.links)} links in this conversation.")
            return
        label, url = chosen
        clean_url, removed = web.strip_tracking(url)
        text = Text()
        text.append(f"{web.show_host(url)}\n", "bold")
        inner = web.destination(url)
        if inner != url:
            text.append(f"passes you on to {web.show_host(inner)}\n", "bold")
        if label:
            text.append(f"“{label[:120]}”\n", "dim")
        text.append(f"\n{clean_url if len(clean_url) <= 300 else clean_url[:299] + '…'}\n")
        if removed:
            text.append(f"Removed tracking: {', '.join(removed)[:100]}\n", "dim")
        if url in self.misleading:
            text.append(
                "\n⚠ The text of this link names a different site.\n",
                f"bold {palette(self.app)['warning']}",
            )
        detail.update(text)

    def on_input_submitted(self) -> None:
        if chosen := self._chosen():
            webbrowser.open(web.strip_tracking(chosen[1])[0])
            self.dismiss()

    def action_copy_link(self) -> None:
        if chosen := self._chosen():
            self.app.copy_to_clipboard(web.strip_tracking(chosen[1])[0])
            self.notify("Copied the address", timeout=2)
