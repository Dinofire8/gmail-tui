import copy
from dataclasses import replace
from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, Select, Static, Switch, TextArea

from gmail_tui import accounts, desktop, omarchy
from gmail_tui.config import CONFIG_PATH, CUSTOM, changed, save_config, valid_color
from gmail_tui.tui.account_colors import AccountColors
from gmail_tui.tui.mail_watch import NotificationSettings
from gmail_tui.tui.offline import OfflineSettings
from gmail_tui.tui.screens.dialogs import Confirm

COLORS = {
    "primary": "Main color",
    "secondary": "Selected row",
    "highlight": "Active border",
    "border": "Border",
    "background": "Background",
    "surface": "Fields and bars",
    "text": "Text",
    "text_muted": "Dim text",
}
REFRESH = [
    ("Every 30 seconds", 30), ("Every minute", 60), ("Every 2 minutes", 120),
    ("Every 5 minutes", 300), ("Every 15 minutes", 900), ("Off", 0),
]
UNDO = [
    ("Off", 0), ("5 seconds", 5), ("10 seconds", 10), ("20 seconds", 20), ("30 seconds", 30),
    ("1 minute", 60),
]
REMIND = [("When it starts", 0), ("5 minutes", 5), ("10 minutes", 10), ("30 minutes", 30), ("1 hour", 60)]
PAGE = [(str(n), n) for n in (20, 50, 100, 200)]


def including(options: list[tuple[str, int]], value: int, unit: str = "") -> list[tuple[str, int]]:
    """Keep a value that was set by hand in the config file."""
    known = any(value == v for _, v in options)
    return options if known else [*options, (f"{value}{unit}", value)]


def color_schemes(app) -> list[tuple[str, str]]:
    names = sorted(
        n for n in app.available_themes
        if n != "purple" and not n.startswith(("custom-", "ansi-", "omarchy-"))
    )
    schemes = [("Purple (default)", "purple")]
    if omarchy.available():
        schemes.append(("Follow Omarchy", omarchy.OMARCHY))
    schemes += [(n.replace("-", " ").title(), n) for n in names]
    return [*schemes, ("Custom colors", CUSTOM)]


class SettingsScreen(Screen):
    BINDINGS = [("ctrl+s", "save", "Save"), ("escape", "close", "Back")]

    def compose(self) -> ComposeResult:
        cfg, account = self.app.cfg, self.app.account
        inbox = cfg["inbox"]
        schemes = color_schemes(self.app)
        scheme = cfg["color_scheme"]
        if scheme not in [value for _, value in schemes]:
            scheme = "purple"

        yield Header()
        with VerticalScroll(id="settings", can_focus=False):
            yield Static("Appearance", classes="section")
            with Horizontal(classes="field"):
                yield Label("Color scheme")
                yield Select(schemes, value=scheme, allow_blank=False, id="scheme")
            with Vertical(id="custom-colors", classes="open" if scheme == CUSTOM else ""):
                for key, label in COLORS.items():
                    with Horizontal(classes="field"):
                        yield Label(label)
                        yield Input(cfg["theme"][key], id=f"color-{key}", classes="color")
            yield Static("Mail", classes="section")
            with Horizontal(classes="field"):
                yield Label("Messages per load")
                yield Select(
                    including(PAGE, inbox["max_results"]),
                    value=inbox["max_results"], allow_blank=False, id="max_results",
                )
            with Horizontal(classes="field"):
                yield Label("Check for new mail")
                yield Select(
                    including(REFRESH, inbox["refresh_seconds"], " seconds"),
                    value=inbox["refresh_seconds"], allow_blank=False, id="refresh_seconds",
                )
            with Horizontal(classes="field"):
                yield Label("Mark read when opened")
                yield Switch(inbox["mark_read_on_open"], id="mark_read_on_open")
            with Horizontal(classes="field"):
                yield Label("Save attachments in")
                yield Input(cfg["downloads"], id="downloads")
            yield Static("Writing", classes="section")
            with Horizontal(classes="field"):
                yield Label("Time to undo sending")
                yield Select(
                    including(UNDO, cfg["compose"]["undo_seconds"], " seconds"),
                    value=cfg["compose"]["undo_seconds"], allow_blank=False, id="undo_seconds",
                )
            with Horizontal(classes="field"):
                yield Label("Write in Markdown")
                yield Switch(cfg["compose"]["markdown"], id="markdown")
            yield OfflineSettings(cfg["offline"])
            yield NotificationSettings(cfg["notifications"])
            yield Static("Calendar", classes="section")
            with Horizontal(classes="field"):
                yield Label("Week starts on Monday")
                yield Switch(cfg["calendar"]["week_starts_monday"], id="week_starts_monday")
            with Horizontal(classes="field"):
                yield Label("Show reminders")
                yield Switch(cfg["calendar"]["reminders"], id="reminders")
            with Horizontal(classes="field"):
                yield Label("Remind me before")
                yield Select(
                    including(REMIND, cfg["calendar"]["remind_minutes"], " minutes"),
                    value=cfg["calendar"]["remind_minutes"], allow_blank=False, id="remind_minutes",
                )
            if self.app.several:
                yield AccountColors(accounts.load_accounts())
            if account:
                yield Static(f"Account: {account.email}", classes="section", markup=False)
                with Horizontal(classes="field"):
                    yield Label("Your name")
                    yield Input(account.name, placeholder="Shown to recipients", id="name")
                with Horizontal(classes="field"):
                    yield Label("Signature")
                    yield TextArea(account.signature, id="signature")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Settings"
        self.before = self._values()
        self.colors_before = self._account_colors()
        self.query_one("#scheme").focus()

    def _values(self) -> tuple[dict, str, str]:
        """The config, name and signature as entered."""
        cfg = copy.deepcopy(self.app.cfg)
        cfg["color_scheme"] = self.query_one("#scheme", Select).value
        for key in COLORS:
            cfg["theme"][key] = self.query_one(f"#color-{key}", Input).value.strip()
        for key in ("max_results", "refresh_seconds"):
            cfg["inbox"][key] = self.query_one(f"#{key}", Select).value
        cfg["inbox"]["mark_read_on_open"] = self.query_one("#mark_read_on_open", Switch).value
        cfg["compose"]["undo_seconds"] = self.query_one("#undo_seconds", Select).value
        cfg["compose"]["markdown"] = self.query_one("#markdown", Switch).value
        cfg["offline"] = self.query_one(OfflineSettings).values()
        cfg["notifications"] = self.query_one(NotificationSettings).values()
        for key in ("week_starts_monday", "reminders"):
            cfg["calendar"][key] = self.query_one(f"#{key}", Switch).value
        cfg["calendar"]["remind_minutes"] = self.query_one("#remind_minutes", Select).value
        cfg["downloads"] = self.query_one("#downloads", Input).value.strip()
        if not self.app.account:
            return cfg, "", ""
        return (
            cfg,
            self.query_one("#name", Input).value.strip(),
            self.query_one("#signature", TextArea).text.strip(),
        )

    def _account_colors(self) -> dict[str, str]:
        return next((part.values() for part in self.query(AccountColors)), {})

    @on(Select.Changed, "#scheme")
    @on(Input.Changed, ".color")
    def _preview(self) -> None:
        cfg = self._values()[0]
        self.query_one("#custom-colors").set_class(cfg["color_scheme"] == CUSTOM, "open")
        if all(valid_color(color) for color in cfg["theme"].values()):
            self.app.apply_colors(cfg["color_scheme"], cfg["theme"])

    def _problem(self, message: str, field: str) -> None:
        self.notify(message, severity="error", markup=False)
        self.query_one(field).focus()

    def action_save(self) -> None:
        cfg, name, signature = self._values()
        for key, label in COLORS.items():
            if not valid_color(cfg["theme"][key]):
                self.query_one("#scheme", Select).value = CUSTOM
                self.query_one("#custom-colors").add_class("open")
                self._problem(f"{label} isn't a color. Use a code like #9b59b6.", f"#color-{key}")
                return
        folder = Path(cfg["downloads"]).expanduser()
        if not cfg["downloads"] or not folder.is_absolute() or (folder.exists() and not folder.is_dir()):
            self._problem("Enter a full folder path, such as ~/Downloads.", "#downloads")
            return
        quiet = cfg["notifications"]["quiet_hours"]
        if quiet and not desktop.parse_quiet(quiet):
            self._problem("Enter quiet hours such as 22:00-07:00, or nothing.", "#quiet_hours")
            return
        account = self.app.account
        try:
            save_config(changed(cfg, self.app.cfg))
            for part in self.query(AccountColors):
                part.save()
            if account and (name, signature) != (account.name, account.signature):
                account = replace(account, name=name, signature=signature)
                accounts.save_active(account)
                self.app.account = self.app.client.account = account
        except OSError as error:
            self.notify(f"Couldn't save: {error}", severity="error", markup=False)
            return
        self.app.cfg = cfg
        self.app.apply_offline()
        self.app.notify(f"Saved to {CONFIG_PATH}", markup=False)
        self.dismiss()

    @work
    async def action_close(self) -> None:
        if self._values() != self.before or self._account_colors() != self.colors_before:
            if not await self.app.push_screen_wait(Confirm("Discard your changes?", "Discard")):
                return
            self.app.apply_colors(self.app.cfg["color_scheme"], self.app.cfg["theme"])
        self.dismiss()
