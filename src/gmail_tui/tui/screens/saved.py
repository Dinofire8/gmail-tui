"""The Drafts and Outbox screens."""

import time
from datetime import datetime

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from gmail_tui import drafts, outbox
from gmail_tui.drafts import DRAFT, Saved
from gmail_tui.models import split_addresses
from gmail_tui.outbox import FAILED, PARTIAL, QUEUED, SENDING, UNSURE
from gmail_tui.schedule import describe, short, span
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.send_later import SendLater
from gmail_tui.tui.sending import subject
from gmail_tui.tui.tasks import in_thread


def people(saved: Saved) -> str:
    found = split_addresses(saved.draft.to, saved.draft.cc)
    return ", ".join(name or addr for name, addr in found) or saved.draft.to or "(no recipient)"


def status(saved: Saved) -> tuple[str, str]:
    """A short line about a message, and its style."""
    if saved.state == QUEUED:
        left = saved.send_at - time.time()
        if left < 60:
            return f"Sends in {span(left)}", "bold"
        return f"{short(datetime.fromtimestamp(saved.send_at))} · in {span(left)}", ""
    return {
        SENDING: ("… Sending", "bold"),
        FAILED: ("✗ Not sent", "bold red"),
        UNSURE: ("? May have been sent", "bold yellow"),
        PARTIAL: ("! Sent to some", "bold yellow"),
    }.get(saved.state, (f"Saved {short(datetime.fromtimestamp(saved.saved_at))}", "dim"))


class SavedScreen(Screen):
    """A list of saved messages beside a preview."""

    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("e", "edit", "Edit"),
        ("d", "delete", "Delete"),
        Binding("j", "step(1)", "Down", show=False),
        Binding("k", "step(-1)", "Up", show=False),
    ]
    HEADING = ""
    EMPTY = ""
    HELP_TEXT = ""
    DEFAULT_CSS = "SavedScreen #saved-help { height: auto; padding: 0 1; color: $text-muted; }"

    def __init__(self) -> None:
        super().__init__()
        self.items: list[Saved] = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(self.HELP_TEXT, id="saved-help")
        with Horizontal(id="panes"):
            with Vertical(id="list-panel"):
                yield OptionList(id="thread-list")
            with VerticalScroll(id="reader"):
                yield Static(id="message", markup=False)
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = self.HEADING
        self.options = self.query_one(OptionList)
        self.options.focus()

    def on_screen_resume(self) -> None:
        self.reload()

    @work(exclusive=True, group="reload")
    async def reload(self) -> None:
        self.show(await self.find())

    async def find(self) -> list[Saved]:
        raise NotImplementedError

    def show(self, items: list[Saved]) -> None:
        """Update in place while the same messages are listed, so nothing jumps."""
        current = self.current()
        same = [s.id for s in items] == [s.id for s in self.items] and self.options.option_count
        self.items = items
        if same:
            for index, item in enumerate(items):
                self.options.replace_option_prompt_at_index(index, self.row(item))
        else:
            index = self.options.highlighted or 0
            self.options.clear_options()
            self.options.add_options(
                [Option(self.row(s)) for s in items] or [Option(self.EMPTY, disabled=True)]
            )
            if items:
                ids = [s.id for s in items]
                index = ids.index(current.id) if current and current.id in ids else index
                self.options.highlighted = min(index, len(items) - 1)
        self.query_one("#list-panel").border_title = f"{self.HEADING} · {len(items)}"
        self.preview()

    def current(self) -> Saved | None:
        index = self.options.highlighted
        return self.items[index] if index is not None and index < len(self.items) else None

    def row(self, saved: Saved) -> Table:
        text, style = status(saved)
        row = Table.grid(expand=True, padding=(0, 1, 0, 0))
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True)
        row.add_row(Text(people(saved)), Text(text, style))
        clip = f"📎 {len(saved.files)}" if saved.files else ""
        about = saved.draft.subject or "(no subject)"
        if saved.note:
            about += f" · {saved.note}"
        row.add_row(Text(about, "dim"), Text(clip, "dim"))
        return row

    @on(OptionList.OptionHighlighted)
    def preview(self) -> None:
        saved = self.current()
        text = Text()
        if saved:
            if saved.state == QUEUED:
                text.append(f"Sends {describe(datetime.fromtimestamp(saved.send_at))}\n\n", "bold")
            elif saved.state != DRAFT:
                text.append("{}\n".format(status(saved)[0]), status(saved)[1])
            if saved.note:
                text.append(f"{saved.note}\n\n")
            draft = saved.draft
            for label, value in (
                ("From", saved.account), ("To", draft.to), ("Cc", draft.cc),
                ("Subject", draft.subject), ("Attached", ", ".join(saved.files)),
            ):
                if value:
                    text.append(f"{label}: ", "dim")
                    text.append(f"{value}\n")
            text.append(f"\n{draft.body}")
        self.query_one("#message", Static).update(text)

    @on(OptionList.OptionSelected)
    def _selected(self) -> None:
        self.action_edit()

    def action_step(self, step: int) -> None:
        self.options.action_cursor_down() if step > 0 else self.options.action_cursor_up()

    def _busy(self) -> None:
        self.notify("This message is open or being sent, here or in another window.", severity="warning")
        self.reload()

    @work(exclusive=True, group="act")
    async def action_edit(self) -> None:
        if saved := self.current():
            if not await self.app.sender.edit(saved.id, (DRAFT, *outbox.WAITING)):
                self._busy()

    @work(exclusive=True, group="act")
    async def action_delete(self) -> None:
        saved = self.current()
        if saved and await self.app.push_screen_wait(
            Confirm(f"Delete {subject(saved)} for good?", "Delete")
        ):
            if not await self.app.sender.delete(saved, (DRAFT, *outbox.WAITING)):
                self._busy()
            self.reload()


class DraftsScreen(SavedScreen):
    HEADING = "Drafts"
    EMPTY = "No drafts"
    HELP_TEXT = "Messages you haven't sent. They're kept on this computer only."

    async def find(self) -> list[Saved]:
        return await in_thread(drafts.drafts)


class OutboxScreen(SavedScreen):
    HEADING = "Outbox"
    EMPTY = "Nothing waiting to be sent"
    HELP_TEXT = (
        "Mail is sent only while gmail-tui is running. "
        "If it's closed at the time, it goes out when you next open it."
    )
    BINDINGS = [
        ("s", "send_now", "Send now/retry"),
        ("t", "change_time", "Change time"),
        ("x", "cancel", "Cancel, keep as draft"),
        ("c", "check", "Look in Sent"),
    ]

    def on_mount(self) -> None:
        super().on_mount()
        self.set_interval(1, self._follow)

    async def find(self) -> list[Saved]:
        await self.app.sender.refresh()
        return self._ordered()

    def _ordered(self) -> list[Saved]:
        return sorted(
            self.app.sender.items, key=lambda s: (s.state not in outbox.ATTENTION, s.send_at)
        )

    def _follow(self) -> None:
        if self.is_current:
            self.show(self._ordered())

    @work(exclusive=True, group="act")
    async def action_send_now(self) -> None:
        saved = self.current()
        if not saved:
            return
        if saved.state == PARTIAL:
            self.notify("Some people already got this. Edit it to choose who to send it to.")
            return
        if saved.state == UNSURE:
            answer = await self.app.push_screen_wait(Choice(
                f"{subject(saved)} may already have arrived. Sending it again could deliver it twice.",
                ("cancel", "Cancel"), ("check", "Look in Sent first"), ("send", "Send again"),
            ))
            if answer == "check":
                self.action_check()
            if answer != "send":
                return
        await self.app.sender.send_now([saved])
        self.reload()

    @work(exclusive=True, group="act")
    async def action_change_time(self) -> None:
        saved = self.current()
        if not saved:
            return
        if saved.state not in (QUEUED, FAILED):
            self.notify("Only messages that weren't sent can be given a new time.")
            return
        when = await self.app.push_screen_wait(SendLater())
        if when is None:
            return
        try:
            done = await in_thread(lambda: outbox.change(
                saved.id, (QUEUED, FAILED), state=QUEUED, send_at=when.timestamp(), note=""
            ))
        except OSError as error:
            self.notify(f"Couldn't save: {error}", severity="error", markup=False)
            return
        if done:
            self.app.sender.add(done)
            self.reload()
        else:
            self._busy()

    @work(exclusive=True, group="act")
    async def action_cancel(self) -> None:
        if saved := self.current():
            if await self.app.sender.cancel(saved):
                self.notify("Moved to Drafts")
                self.reload()
            else:
                self._busy()

    @work(exclusive=True, group="check")
    async def action_check(self) -> None:
        """Settle an uncertain message by looking for its ID in the Sent folder."""
        saved = self.current()
        if not saved or saved.state != UNSURE:
            self.notify("Only needed for messages that may have been sent.")
            return
        self.notify("Looking in Sent…", timeout=2)
        try:
            client = self.app.sender.client_for(saved.account)
            found = await in_thread(client.was_sent, saved.message_id)
        except Exception as error:
            self.notify(f"Couldn't look: {error}", severity="error", markup=False)
            return
        if not found:
            self.notify(
                "It isn't in Sent, so it probably wasn't sent. Press s to send it again.", timeout=10
            )
        elif await self.app.push_screen_wait(Choice(
            f"{subject(saved)} is in Sent, so it did go out.",
            ("remove", "Remove from Outbox"), ("keep", "Keep"),
        )) == "remove":
            await self.app.sender.delete(saved, (UNSURE,))
            self.reload()
