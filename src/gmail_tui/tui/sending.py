"""Runs the outbox while the app is open: the clock, the countdown and undo."""

import asyncio
import math
import time
from datetime import datetime

from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static, TextArea

from gmail_tui import accounts, drafts, outbox
from gmail_tui.client import MailClient, MailError
from gmail_tui.drafts import Saved
from gmail_tui.outbox import FAILED, PARTIAL, QUEUED, SENT, UNSURE
from gmail_tui.schedule import short
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.tasks import in_thread

GRACE = 10  # seconds to stop a message that nobody is expecting to go out now
RELOAD = 15  # seconds between looks at what another copy of the app changed


def subject(saved: Saved) -> str:
    text = saved.draft.subject.strip() or "(no subject)"
    return f"“{text[:40]}…”" if len(text) > 41 else f"“{text}”"


class SendBar(Static):
    """Counts down above the footer. Clicking it is the same as undo."""

    DEFAULT_CSS = """
    SendBar {
        dock: bottom; height: 1; margin-bottom: 1; padding: 0 1;
        background: $secondary; color: $foreground;
    }
    """

    def on_click(self) -> None:
        self.app.run_worker(self.app.sender.undo(), group="undo", exclusive=True)


class Sender:
    def __init__(self, app) -> None:
        self.app = app
        self.items: list[Saved] = []
        self.active: set[str] = set()
        self.paused: dict[str, float] = {}  # couldn't be marked on disk; when to try again
        self.changes = 0
        self.reloaded = 0.0
        self.bar: SendBar | None = None

    def start(self) -> None:
        self.app.run_worker(self._start())

    async def _start(self) -> None:
        await self.refresh(first=True)
        self.app.set_interval(0.5, self.tick)
        self.tick()

    @property
    def window(self) -> int:
        return max(self.app.cfg["compose"]["undo_seconds"], GRACE)

    # --- keeping up with the disk ---

    async def refresh(self, first: bool = False) -> None:
        def look():
            died = outbox.recover()
            late = outbox.postpone_late(self.window, 0 if first else outbox.LATE)
            return died, late, outbox.outbox()

        self.reloaded = time.time()
        while True:
            before = self.changes
            try:
                died, late, items = await in_thread(look)
            except OSError as error:
                self._tell(f"Can't read the outbox: {error}", "error")
                return
            for saved, due in late:
                self._tell(
                    f"{subject(saved)} was due {short(datetime.fromtimestamp(due))}. "
                    "It's about to be sent. Ctrl+Z stops it.", "warning",
                )
            if died:
                self._tell(
                    f"{subject(died[0])} may or may not have been sent. "
                    "Open the Outbox (O) to decide what to do.", "error",
                )
            if before == self.changes:
                self.items = items
                return

    def add(self, saved: Saved) -> None:
        self.changes += 1
        self.items = [*(s for s in self.items if s.id != saved.id), saved]
        self.tick()

    def _tell(self, text: str, severity: str = "information") -> None:
        self.app.notify(text, severity=severity, timeout=12, markup=False)

    # --- the clock ---

    def tick(self) -> None:
        now = time.time()
        overdue = False
        for item in self.items:
            if item.state != QUEUED or item.send_at > now or item.id in self.active:
                continue
            if self.paused.get(item.id, 0) > now:
                continue
            if now - item.send_at > outbox.LATE:
                overdue = True  # the computer was asleep: warn before sending
            else:
                self.app.run_worker(self.send(item.id))
        if now - self.reloaded > (2 if overdue else RELOAD):
            self.app.run_worker(self.refresh(), group="outbox-refresh", exclusive=True)
        self._show_bar(now)
        self._show_count()

    def _show_count(self) -> None:
        """Say on the home screen's menu if the outbox isn't empty."""
        for menu in self.app.screen.query("#menu").results(OptionList):
            urgent, waiting = self.attention(), sum(s.state == QUEUED for s in self.items)
            label = "O  Outbox" + (f" · {waiting} waiting" if waiting else "")
            if urgent:
                label = f"O  Outbox · {urgent} need{'s' if urgent == 1 else ''} attention"
            if str(menu.get_option("outbox").prompt) != label:
                menu.replace_option_prompt("outbox", label)

    def leaving(self) -> list[Saved]:
        """Messages about to go that can still be stopped, the latest first."""
        limit = time.time() + self.window
        found = [
            s for s in self.items
            if s.state == QUEUED and s.send_at <= limit and s.id not in self.active
        ]
        return sorted(found, key=lambda s: s.saved_at, reverse=True)

    def _show_bar(self, now: float) -> None:
        leaving = self.leaving()
        if self.bar and (not self.bar.is_attached or not leaving):
            if self.bar.is_attached:
                self.bar.remove()
            self.bar = None
        if not leaving:
            return
        screen = self.app.screen
        if not isinstance(screen, ModalScreen) and screen.is_attached:
            if self.bar is None or self.bar.screen is not screen:
                if self.bar:
                    self.bar.remove()
                self.bar = SendBar(markup=False)
                screen.mount(self.bar)
        if self.bar:
            left = max(0.0, leaving[0].send_at - now)
            full = min(10, math.ceil(10 * left / self.window))
            more = f" (+{len(leaving) - 1} more)" if len(leaving) > 1 else ""
            how = "Ctrl+Z" if self.can_undo_by_key() else "click here"
            self.bar.update(
                f"{'█' * full}{'░' * (10 - full)} Sending in {math.ceil(left)}s · {how} to undo · "
                f"{subject(leaving[0])}{more}"
            )

    # --- sending ---

    def client_for(self, email: str) -> MailClient:
        if self.app.account and self.app.account.email == email:
            return self.app.client
        for account in accounts.load_accounts():
            if account.email == email:
                return self.app.make_client(account)
        raise MailError(f"{email} isn't set up in this app any more.")

    async def send(self, ident: str) -> None:
        if ident in self.active:
            return
        self.active.add(ident)
        self.app.pending += 1
        clients = []

        def remember(email: str) -> MailClient:
            clients.append(self.client_for(email))
            return clients[0]

        done = None
        try:
            done = await in_thread(outbox.deliver, ident, remember)
        except Exception as error:
            self.paused[ident] = time.time() + 60
            self._tell(f"Not sent, will try again in a minute: {error}", "error")
        finally:
            self.app.pending -= 1
            self.changes += 1
            if done and done[0].state == SENT:
                self.items = [s for s in self.items if s.id != ident]
            elif done:
                self.items = [done[0] if s.id == ident else s for s in self.items]
            self.active.discard(ident)
        if done is None:
            await self.refresh()
            return
        saved, message = done
        if saved.state == SENT:
            self.app.notify(f"Sent {subject(saved)}", timeout=3, markup=False)
        elif saved.state == PARTIAL:
            self._tell(saved.note, "warning")
        elif saved.state == UNSURE:
            self._tell(f"{subject(saved)} may have been sent. Open the Outbox (O) to decide.", "error")
        elif saved.state == FAILED:
            self._tell(f"{subject(saved)} is in the Outbox (O). {saved.note}", "error")
        if saved.state in (SENT, PARTIAL):
            self.app.run_worker(self._save_copy(clients[0], message))

    async def _save_copy(self, client: MailClient, message) -> None:
        self.app.pending += 1
        try:
            await in_thread(client.save_sent, message)
        except Exception as error:
            self._tell(f"The message was sent, but no copy was saved in Sent: {error}", "warning")
        finally:
            self.app.pending -= 1

    async def send_now(self, items: list[Saved]) -> bool:
        """Send these without waiting. Returns whether all of them went."""
        states = (QUEUED, FAILED, UNSURE)
        for item in items:
            try:
                changed = await in_thread(lambda: outbox.change(
                    item.id, states, state=QUEUED, send_at=time.time(), note=""
                ))
            except OSError as error:
                self._tell(f"Not sent: {error}", "error")
                return False
            if changed is None:
                self._tell(f"{subject(item)} is in use or already gone.", "warning")
                await self.refresh()
                return False
            self.changes += 1
            self.items = [changed if s.id == item.id else s for s in self.items]
        await asyncio.gather(*(self.send(item.id) for item in items))
        return not {s.id for s in self.items} & {item.id for item in items}

    # --- taking back ---

    def can_undo_by_key(self) -> bool:
        """In a text field, Ctrl+Z undoes typing instead."""
        return not isinstance(self.app.focused, (Input, TextArea))

    async def edit(self, ident: str, states: tuple[str, ...]) -> bool:
        """Open a saved message for writing again."""
        from gmail_tui.tui.screens.compose import ComposeScreen

        if self.app.account is None:
            self._tell("Add an account first.", "warning")
            return False
        try:
            opened = await in_thread(outbox.reopen, ident, states)
        except OSError as error:
            self._tell(f"Can't open this message: {error}", "error")
            return False
        self.changes += 1
        self.items = [s for s in self.items if s.id != ident]
        if opened is None:
            await self.refresh()
            return False
        held, saved = opened
        self.app.push_screen(ComposeScreen(saved.draft, held=held, saved=saved))
        return True

    async def undo(self) -> None:
        leaving = self.leaving()
        if not leaving and self.active:
            self._tell("Too late, it's already on its way.", "warning")
        elif not leaving:
            self._tell("Nothing to undo. Messages can be stopped only before they're sent.")
        elif not await self.edit(leaving[0].id, (QUEUED,)):
            self._tell("Too late, it's already on its way.", "warning")

    def attention(self) -> int:
        return sum(s.state in outbox.ATTENTION for s in self.items)

    async def cancel(self, item: Saved) -> bool:
        """Move a message back to Drafts without opening it."""
        try:
            opened = await in_thread(outbox.reopen, item.id, outbox.WAITING)
        except OSError as error:
            self._tell(f"Can't change this message: {error}", "error")
            return False
        if opened:
            opened[0].release()
        self.changes += 1
        await self.refresh()
        return opened is not None

    async def delete(self, item: Saved, states: tuple[str, ...]) -> bool:
        try:
            done = await in_thread(drafts.discard, item.id, states)
        except OSError as error:
            self._tell(f"Couldn't delete it: {error}", "error")
            return False
        self.changes += 1
        await self.refresh()
        return done


def quit_question(sender: Sender) -> Choice | None:
    """What quitting now means for messages that are still waiting."""
    leaving = sender.leaving()
    later = sorted(
        (s for s in sender.items if s.state == QUEUED and s not in leaving),
        key=lambda s: s.send_at,
    )
    lines = []
    if leaving:
        what = subject(leaving[0]) if len(leaving) == 1 else f"{len(leaving)} messages"
        lines.append(f"{what} {'is' if len(leaving) == 1 else 'are'} about to be sent.")
    if later:
        due = short(datetime.fromtimestamp(later[0].send_at))
        lines.append(
            f"{subject(later[0])} is scheduled for {due}." if len(later) == 1
            else f"{len(later)} messages are scheduled, the first for {due}."
        )
    if not lines:
        return None
    lines.append(
        "\nNothing is sent while gmail-tui is closed. Messages that come due "
        "in the meantime go out the next time you open it."
    )
    answers = [("stay", "Stay"), ("quit", "Quit anyway")]
    if leaving:
        answers.insert(1, ("send", "Send now, then quit"))
    return Choice("\n".join(lines), *answers)
