"""Changes on their way to the server, in order. Some are held back so they can be undone."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

from gmail_tui.later import Item
from gmail_tui.models import Thread
from gmail_tui.tui.tasks import in_thread

HOLD_SECONDS = 6  # how long U can take back an archive or trash


@dataclass(eq=False)
class Change:
    function: Callable
    args: tuple
    failed: Callable[[], None] | None = None
    # Set for moves:
    thread: Thread | None = None
    snooze: Item | None = None  # what the move cleared, put back with it


class ChangeQueue:
    """Everything in here counts as pending, so quitting waits for it."""

    def __init__(self, app) -> None:
        self.app = app
        self.held: list[Change] = []
        self.sending: list[Change] = []
        # Changes to one account go in order. A slow account doesn't hold up the others.
        self.turns: dict[object, asyncio.Lock] = {}
        self.last_error = ("", 0.0)

    def add(self, change: Change, hold: float | None = 0) -> Change:
        """Send a change after `hold` seconds, or only on release if that's None."""
        self.app.pending += 1
        self.held.append(change)
        if hold:
            self.app.set_timer(hold, lambda: self.release(change))
        elif hold == 0:
            self.release(change)
        return change

    def cancel(self, change: Change) -> bool:
        """Take back a change. False if it has already been sent."""
        if change not in self.held:
            return False
        self.held.remove(change)
        self.app.pending -= 1
        return True

    def release(self, change: Change) -> None:
        if change in self.held:
            self.held.remove(change)
            self.sending.append(change)
            self.app.run_worker(self._send(change))

    def flush(self) -> None:
        for change in list(self.held):
            self.release(change)

    def moves(self, client) -> list[Change]:
        """The moves in one account that aren't finished.

        Compares accounts, as switching to another one and back makes a new client.
        """
        email = client.account.email
        return [
            c for c in (*self.held, *self.sending)
            if c.thread and c.function.__self__.account.email == email
        ]

    def moving(self, client) -> set[tuple[str, int]]:
        """The folder and UID of mail that is about to leave."""
        return {(change.args[0], uid) for change in self.moves(client) for uid in change.args[1]}

    async def _send(self, change: Change) -> None:
        try:
            owner = getattr(change.function, "__self__", None)
            async with self.turns.setdefault(owner, asyncio.Lock()):
                await in_thread(change.function, *change.args)
        except Exception as error:
            text, now = str(error) or type(error).__name__, time.monotonic()
            # A batch that fails usually fails for one reason.
            if self.last_error[0] != text or now - self.last_error[1] > 5:
                self.app.notify(text, severity="error", timeout=8, markup=False)
            self.last_error = (text, now)
            if change.failed:
                change.failed()
        finally:
            self.sending.remove(change)
            self.app.pending -= 1
