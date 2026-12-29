import asyncio
import threading

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Label, ProgressBar

from gmail_tui import insights
from gmail_tui.tui.tasks import in_thread


class ScanDialog(ModalScreen[insights.Scan | None]):
    """Reads recent headers, and returns the new scan if it should be shown."""

    BINDINGS = [("escape", "stop", "Stop")]

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit
        self.stopped = threading.Event()

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Reading headers…", id="scan-status", markup=False)
            yield ProgressBar(total=self.limit, show_eta=False, id="scan-bar")
            yield Label("Only senders, subjects and dates are read. They stay on this computer.")
            with Horizontal(classes="buttons"):
                yield Button("Stop", id="stop")

    def on_mount(self) -> None:
        self._read()

    def on_unmount(self) -> None:
        self.stopped.set()

    def on_button_pressed(self) -> None:
        self.action_stop()

    def action_stop(self) -> None:
        self.stopped.set()
        self.query_one("#scan-status", Label).update("Stopping…")

    def _show_progress(self, folder: str, count: int) -> None:
        if self.is_mounted and not self.stopped.is_set():
            self.query_one("#scan-status", Label).update(
                f"{folder}: read {count:,} of the last {self.limit:,} messages"
            )
            self.query_one(ProgressBar).update(progress=count)

    @work
    async def _read(self) -> None:
        loop, email = asyncio.get_running_loop(), self.app.account.email

        def progress(folder: str, count: int) -> None:
            loop.call_soon_threadsafe(self._show_progress, folder, count)

        try:
            scan = await in_thread(
                insights.scan_mailbox, self.app.client, self.limit, progress, self.stopped
            )
            if self.stopped.is_set():
                # Part of the mail is better than none, but not than an older full scan.
                if not scan.records or await in_thread(insights.load, email):
                    self.dismiss(None)
                    return
                self.app.notify("Stopped early, so this covers only part of your mail.")
            await in_thread(insights.save, email, scan)
        except Exception as error:
            self.app.notify(str(error) or type(error).__name__, severity="error", timeout=8, markup=False)
            self.dismiss(None)
            return
        self.dismiss(scan)
