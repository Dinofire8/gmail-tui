import asyncio
import mimetypes
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Footer, Header, Input, Label, Select, Static, TextArea
from textual.widgets.text_area import Selection

from gmail_tui import accounts, drafts, outbox, signature
from gmail_tui.accounts import Account
from gmail_tui.compose import Draft, build_message, with_signature
from gmail_tui.drafts import DRAFT, Hold, Saved
from gmail_tui.models import Attachment
from gmail_tui.schedule import short
from gmail_tui.templates import fill
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.screens.send_later import SendLater
from gmail_tui.tui.screens.snippets import PickSnippet
from gmail_tui.tui.suggest import AddressSuggester
from gmail_tui.tui.switching import badges_for, by_name, chip
from gmail_tui.tui.tasks import in_thread
from gmail_tui.writing import blanks, count, problems

MAX_ATTACHMENTS = 18 * 1024 * 1024  # both providers cap messages at 25 MB once encoded
AUTOSAVE = 1.0  # seconds from a change to the draft being on disk


class ComposeScreen(Screen):
    BINDINGS = [
        ("ctrl+s", "send", "Send"),
        ("ctrl+l", "later", "Send later"),
        ("ctrl+t", "snippets", "Snippets"),
        ("ctrl+n", "next_blank", "Next blank"),
        ("ctrl+g", "markdown", "Markdown"),
        ("f8", "discard", "Discard"),
        ("escape", "close", "Close, keep draft"),
    ]
    DEFAULT_CSS = "ComposeScreen #compose-status { height: 1; padding: 0 1; color: $text-muted; }"

    def __init__(
        self, draft: Draft | None = None, held: Hold | None = None, saved: Saved | None = None,
        account: Account | None = None, written: bool = False,
    ) -> None:
        """`held` and `saved` are for a message that's already on disk.

        The message is from the active account unless given another one. If it's
        already `written`, the signature goes under the text instead of above it.
        """
        super().__init__()
        self.account = account or self.app.account
        self.choices = by_name(accounts.load_accounts())
        self.held, self.saved = held, saved
        if saved:
            self.draft = saved.draft
            self.account = next(
                (a for a in accounts.load_accounts() if a.email == saved.account), self.account
            )
        else:
            markdown = self.app.cfg["compose"]["markdown"]
            draft = draft or Draft()
            above = draft.body if written else ""
            draft = with_signature(replace(draft, body="") if written else draft, self.account.signature)
            self.draft = replace(draft, body=above + draft.body, markdown=markdown)
        self.attachments = list(self.draft.attachments)
        self.markdown = self.draft.markdown
        self.busy = False  # leaving or sending
        self.resumed = saved is not None
        self.finished = False  # nothing may be saved as a draft any more
        self.save_lock = asyncio.Lock()
        self.save_timer = None
        self.save_status = "Draft saved" if saved else ""
        self.stored: Draft | None = self.draft if saved else None
        self.stored_from = self.account.email

    def compose(self) -> ComposeResult:
        suggester = AddressSuggester(self.app.known_addresses)
        yield Header()
        if len(self.choices) > 1:
            badges = badges_for(self.choices)
            with Horizontal(classes="field"):
                yield Label("From")
                yield Select(
                    [(Text.assemble(chip(badges[a.email]), f" {a.email}"), a.email) for a in self.choices],
                    value=self.account.email, allow_blank=False, id="from",
                )
        with Horizontal(classes="field"):
            yield Label("To")
            yield Input(self.draft.to, id="to", suggester=suggester)
        with Horizontal(classes="field"):
            yield Label("Cc")
            yield Input(self.draft.cc, id="cc", suggester=suggester)
        with Horizontal(classes="field"):
            yield Label("Subject")
            yield Input(self.draft.subject, id="subject")
        with Horizontal(classes="field"):
            yield Label("Attach")
            yield Input(placeholder="Path to a file, then Enter", id="attach")
        yield Static(id="compose-attachments", markup=False)
        yield TextArea(self.draft.body, id="compose-body")
        yield Static(id="compose-status", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._show_sender()
        self.body = self.query_one("#compose-body", TextArea)
        self._show_attachments()
        self._show_status()
        self.query_one("#compose-body" if self.draft.to else "#to").focus()
        if self.saved:
            row, column = self.saved.cursor
            self.body.move_cursor((row, column))
            if self.saved.account != self.account.email:
                self.notify(
                    f"{self.saved.account} isn't set up any more. "
                    f"This will be sent from {self.account.email}.",
                    severity="warning", timeout=10, markup=False,
                )

    def on_unmount(self) -> None:
        if self.held:
            self.held.release()

    def _current(self) -> Draft:
        return Draft(
            to=self.query_one("#to", Input).value,
            cc=self.query_one("#cc", Input).value,
            subject=self.query_one("#subject", Input).value,
            body=self.body.text,
            in_reply_to=self.draft.in_reply_to,
            references=self.draft.references,
            attachments=list(self.attachments),
            markdown=self.markdown,
        )

    @property
    def edited(self) -> bool:
        return self._current() != self.draft

    # --- who it's from ---

    def _show_sender(self) -> None:
        self.title = f"New message from {self.account.email}"

    @on(Select.Changed, "#from")
    def _change_sender(self, event: Select.Changed) -> None:
        account = next((a for a in self.choices if a.email == event.value), self.account)
        if account.email == self.account.email or self.finished:
            return
        untouched = not self.edited
        change = signature.swap(self.body.text, self.account.signature, account.signature)
        if change:
            start, end, text = change
            place = self.body.document.get_location_from_index
            first, last = place(start), place(end)
            selection = self.body.selection
            self.body.replace(text, first, last)
            if max(selection) <= first:
                self.body.selection = selection
        elif self.account.signature.strip() != account.signature.strip():
            self.notify("You changed the signature, so it was left as it is", timeout=4)
        self.account = account
        self._show_sender()
        if untouched:
            self.draft = self._current()  # there's still nothing to keep
        self._changed()

    # --- keeping the draft ---

    @on(Input.Changed)
    @on(TextArea.Changed)
    def _changed(self) -> None:
        self._show_status()
        if self.save_timer is None and not self.finished:
            self.save_timer = self.set_timer(AUTOSAVE, self._autosave)

    @work(group="autosave")
    async def _autosave(self) -> None:
        self.save_timer = None
        await self.keep()

    async def keep(self) -> bool:
        """Put the draft on disk if there's anything new in it. False if that failed."""
        async with self.save_lock:
            draft = self._current()
            stored = draft == self.stored and self.stored_from == self.account.email
            if self.finished or stored or (self.held is None and not self.edited):
                return True
            try:
                await self._store(draft, DRAFT, note=self.saved.note if self.saved else "")
            except OSError as error:
                self.save_status = f"Draft not saved: {error}"
                self._show_status()
                return False
            self.save_status = f"Draft saved {datetime.now():%H:%M}"
            self._show_status()
            return True

    async def _store(self, draft: Draft, state: str, **fields) -> Saved:
        def write() -> None:
            if self.held is None:
                self.held = drafts.create()
            self.stored = None  # until the write is known to have worked
            self.held.save(saved)

        saved = Saved(
            self.account.email, draft, state,
            cursor=self.body.cursor_location, saved_at=time.time(), **fields,
        )
        await in_thread(write)
        self.saved, self.stored, self.stored_from = saved, draft, saved.account
        return saved

    async def _drop(self) -> None:
        self.finished = True
        async with self.save_lock:
            if self.held:
                await in_thread(self.held.delete)

    # --- what the screen shows ---

    def _show_attachments(self) -> None:
        widget = self.query_one("#compose-attachments", Static)
        widget.display = bool(self.attachments)
        widget.update("Attached: " + ", ".join(a.filename for a in self.attachments))

    def _show_status(self) -> None:
        text = self.body.text
        parts = [count(text)]
        if left := len(blanks(text)):
            parts.append(f"{left} blank{'' if left == 1 else 's'} to fill in")
        if self.markdown:
            parts.append("Markdown on")
        if self.save_status:
            parts.append(self.save_status)
        self.query_one("#compose-status", Static).update(" · ".join(parts))

    # --- writing ---

    @on(Input.Submitted)
    def _next_field(self, event: Input.Submitted) -> None:
        if event.input.id == "attach" and event.value.strip():
            self._add_file(event.value.strip())
        else:
            self.focus_next()

    def _add_file(self, value: str) -> None:
        path = Path(value.strip("'\"")).expanduser()
        try:
            if not path.is_file():
                raise OSError(f"Not a file: {path}")
            total = path.stat().st_size + sum(len(a.data) for a in self.attachments)
            if total > MAX_ATTACHMENTS:
                raise OSError("Attachments are limited to 18 MB in total.")
            data = path.read_bytes()
        except OSError as error:
            self.notify(str(error), severity="error", markup=False)
            return
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.attachments.append(Attachment(path.name, kind, data))
        self.query_one("#attach", Input).value = ""
        self._show_attachments()
        self._changed()

    def action_markdown(self) -> None:
        self.markdown = not self.markdown
        self.notify(
            "Markdown on: sent as formatted text, with a plain copy" if self.markdown
            else "Markdown off: sent as plain text", timeout=3,
        )
        self._changed()

    @work(exclusive=True, group="snippets")
    async def action_snippets(self) -> None:
        item = await self.app.push_screen_wait(PickSnippet())
        if item is None:
            return
        to = self.query_one("#to", Input).value
        subject = self.query_one("#subject", Input)
        if item.subject and not subject.value.strip():
            subject.value = fill(item.subject, self.account, to)
        start, end = sorted(self.body.selection)
        self.body.replace(fill(item.body, self.account, to), start, end, maintain_selection_offset=False)
        self.body.focus()
        after = self.body.cursor_location
        self.body.move_cursor(start)
        if not self._select_blank(until=after):
            self.body.move_cursor(after)

    def _select_blank(self, until: tuple[int, int] | None = None) -> bool:
        """Select the next {blank}, so typing replaces it."""
        document, found = self.body.document, blanks(self.body.text)
        if until:
            end = document.get_index_from_location(until)
            found = [span for span in found if span[1] <= end]
        if not found:
            return False
        here = document.get_index_from_location(max(self.body.selection))
        start, end = next((span for span in found if span[0] >= here), found[0])
        self.body.selection = Selection(
            document.get_location_from_index(start), document.get_location_from_index(end)
        )
        self.body.scroll_cursor_visible()
        return True

    def action_next_blank(self) -> None:
        self.body.focus()
        if not self._select_blank():
            self.notify("No blanks to fill in", timeout=2)

    # --- leaving ---

    @work(group="leave")
    async def action_close(self) -> None:
        if self.busy:
            return
        self.busy = True
        try:
            if not await self.keep():
                if not await self.app.push_screen_wait(
                    Confirm("This draft can't be saved. Close it and lose the changes?", "Close")
                ):
                    return
            elif self.held and not self.resumed and not self.edited:
                await self._drop()  # changed back to how it started
            elif self.held:
                self.app.notify("Kept in Drafts (D)", timeout=3)
            self.finished = True
            self.dismiss()
        finally:
            self.busy = self.finished

    @work(group="leave")
    async def action_discard(self) -> None:
        if self.busy:
            return
        self.busy = True
        try:
            if (self.edited or self.held) and not await self.app.push_screen_wait(
                Confirm("Discard this message for good?", "Discard")
            ):
                return
            await self._drop()
            self.dismiss()
        finally:
            self.busy = self.finished

    @work(group="send")
    async def action_send(self) -> None:
        await self._queue()

    @work(group="send")
    async def action_later(self) -> None:
        if self.busy:
            return
        if when := await self.app.push_screen_wait(SendLater()):
            await self._queue(when)

    async def _queue(self, when: datetime | None = None) -> None:
        """Check the message and hand it to the outbox."""
        if self.busy:  # a second Ctrl+S must not queue it twice
            return
        self.busy = True
        try:
            draft = self._current()
            build_message(self.account, replace(draft, attachments=[], markdown=False))
            found = problems(draft)
            if self.saved and self.saved.note:
                found.insert(0, self.saved.note)
            if found and await self.app.push_screen_wait(Choice(
                "Before this goes out:\n\n" + "\n".join(f"• {line}" for line in found),
                ("edit", "Keep editing"), ("send", "Send anyway"),
            )) != "send":
                return
            async with self.save_lock:
                self.finished = True
                delay = self.app.cfg["compose"]["undo_seconds"]
                saved = await self._store(
                    draft, outbox.QUEUED,
                    send_at=when.timestamp() if when else time.time() + delay,
                    message_id=outbox.new_message_id(self.account.email),
                )
        except (ValueError, OSError) as error:
            self.finished = False
            self.notify(str(error), severity="error", timeout=10, markup=False)
            return
        finally:
            self.busy = self.finished
        self.held.release()
        self.app.sender.add(saved)
        if when:
            self.app.notify(
                f"Will be sent {short(when)}, if gmail-tui is running then. See the Outbox (O).",
                timeout=6, markup=False,
            )
        self.dismiss()
