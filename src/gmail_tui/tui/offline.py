import time

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Label, Select, Static, Switch

from gmail_tui import store
from gmail_tui.offline import when
from gmail_tui.tui.tasks import in_thread

SIZES = (50, 100, 200, 500, 1000)


def is_offline(client) -> bool:
    return getattr(client, "offline", False)


def saved_list(client, folder: str, limit: int):
    """The saved list, if this client keeps one."""
    read = getattr(client, "saved_list", None)
    return read(folder, limit) if read else None


class OfflineBar(Static):
    """Says when saved mail is being shown, and tries to connect again.

    While there is a connection, it saves unread mail for later in quiet moments.
    """

    DEFAULT_CSS = """
    OfflineBar { display: none; height: 1; padding: 0 1; background: $warning-muted; color: $text-warning; }
    OfflineBar.offline { display: block; }
    """
    TICK = 0.5
    RETRY = 15

    def __init__(self) -> None:
        super().__init__(markup=False)
        self.tried_at = 0.0
        self.working = False

    def on_mount(self) -> None:
        self.set_interval(self.TICK, self._look)

    def _look(self) -> None:
        client = getattr(self.screen, "client", None) or self.app.client
        if not self.screen.is_current:
            return
        offline = is_offline(client)
        if offline != self.has_class("offline"):
            self.tried_at = time.monotonic()
            self.set_class(offline, "offline")
            if not offline:
                self.notify("Connected again", timeout=3)
        if offline:
            saved = client.saved_at
            self.update(f"Offline, showing saved mail from {when(saved)}" if saved else "Offline")
        if self.working or self.screen.loading_list or self.app.pending:
            return
        if offline and time.monotonic() - self.tried_at >= self.RETRY:
            self._reconnect(client)
        elif getattr(client, "has_ahead", False):
            self._fetch_ahead(client)

    @work
    async def _reconnect(self, client) -> None:
        self.working = True
        try:
            await in_thread(client.check)
        except Exception:
            pass  # still offline; the bar already says so
        else:
            self.screen._refresh_quietly()
        finally:
            self.tried_at = time.monotonic()
            self.working = False

    @work
    async def _fetch_ahead(self, client) -> None:
        self.working = True
        try:
            await in_thread(client.fetch_next)
        except Exception:
            pass  # opening the message will show what's wrong
        finally:
            self.working = False


class OfflineSettings(Vertical):
    DEFAULT_CSS = """
    OfflineSettings { height: auto; }
    OfflineSettings #saved-hint { width: 1fr; padding: 1; color: $text-muted; }
    """

    def __init__(self, options: dict) -> None:
        super().__init__()
        self.options = options

    def compose(self) -> ComposeResult:
        size = self.options["max_mb"]
        yield Static("Offline", classes="section")
        with Horizontal(classes="field"):
            yield Label("Save mail for offline")
            yield Switch(self.options["save_mail"], id="save_mail")
            yield Static("Turning this off deletes the saved mail.", id="saved-hint")
        with Horizontal(classes="field"):
            yield Label("Fetch unread mail ahead")
            yield Switch(self.options["fetch_ahead"], id="fetch_ahead")
        with Horizontal(classes="field"):
            yield Label("Space for each account")
            yield Select(
                [(f"{n} MB", n) for n in sorted({*SIZES, size})],
                value=size, allow_blank=False, id="max_mb",
            )
        with Horizontal(classes="field"):
            yield Label("Saved mail")
            yield Button("", id="clear-saved")

    def on_mount(self) -> None:
        self._show_size()

    def _show_size(self) -> None:
        size = store.total_size()
        button = self.query_one("#clear-saved", Button)
        button.label = f"Delete {max(0.1, size / store.MB):.1f} MB" if size else "Nothing saved"
        button.disabled = not size

    def values(self) -> dict:
        return {
            "save_mail": self.query_one("#save_mail", Switch).value,
            "fetch_ahead": self.query_one("#fetch_ahead", Switch).value,
            "max_mb": self.query_one("#max_mb", Select).value,
        }

    @on(Button.Pressed, "#clear-saved")
    def _clear(self) -> None:
        self.app.clear_saved_mail()
        self._show_size()
        self.notify("Deleted the saved mail and recent searches")
