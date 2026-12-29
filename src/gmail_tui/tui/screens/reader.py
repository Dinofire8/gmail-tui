import re
from pathlib import Path

from textual import work
from textual.binding import Binding
from textual.content import Content
from textual.screen import Screen
from textual.widgets import Input, Static

from gmail_tui import export
from gmail_tui import links as web
from gmail_tui.accounts import Account
from gmail_tui.codes import bare
from gmail_tui.models import Email
from gmail_tui.reader import Reading
from gmail_tui.tui.screens.dialogs import Pick
from gmail_tui.tui.screens.xray import LinkScreen, XrayScreen, palette
from gmail_tui.tui.tasks import in_thread


class FindInput(Input):
    """The find bar under an open message."""

    BINDINGS = [
        Binding("escape", "screen.close_find", "Close"),
        Binding("enter,down", "screen.find_step(1)", "Next"),
        Binding("shift+enter,up", "screen.find_step(-1)", "Previous"),
    ]

    def __init__(self) -> None:
        super().__init__(placeholder="Find in message", id="find")


class ReaderScreen(Screen):
    """What an open message can do. The mail screen adds the list next to it."""

    BINDINGS = [
        Binding("X", "xray", "X-ray", show=False),
        Binding("y", "copy_code", "Copy code", show=False),
        Binding("o", "quotes", "Show/hide quotes", show=False),
        Binding("n", "message_step(1)", "Older message", show=False),
        Binding("N", "message_step(-1)", "Newer message", show=False),
        Binding("F", "focus_mode", "Focus mode", show=False),
        Binding("S", "save_message", "Save message", show=False),
        Binding("ctrl+g", "find", "Find in message", show=False),
        Binding("0", "link(0)", show=False, system=True),
        Binding("1", "link(1)", "Open link by number", show=False, key_display="1-9"),
        *(Binding(str(n), f"link({n})", show=False, system=True) for n in range(2, 10)),
    ]

    emails: list[Email]
    _reading: Reading | None = None
    _place: tuple[int, float] | None = None  # message jumped to, and the scroll position then
    _found = 0  # which match is the current one

    @property
    def page(self) -> Reading | None:
        """The open conversation, or None once something else has taken its place."""
        reading = self._reading
        return reading if reading and reading.emails and reading.emails is self.emails else None

    def reading_account(self) -> Account:
        """Whose mail is open. The safety check trusts only that provider's findings."""
        raise NotImplementedError

    async def show_emails(self, emails: list[Email], omitted: int, unread: set[int]) -> None:
        provider = self.reading_account().provider_id
        reading = await in_thread(Reading, emails, omitted, provider, unread)
        self._reading, self._place = reading, None
        if self.page:
            self._paint()

    def _open_page(self) -> Reading | None:
        if not self.page:
            self.notify("Open a message first")
        return self.page

    # --- drawing ---

    def _paint(self) -> None:
        find = self.query_one(FindInput)
        term = find.value.strip() if find.has_class("open") else ""
        text = self.page.render(palette(self.app), everything=bool(term))
        matches = self._matches(term)
        for number, (start, end) in enumerate(matches):
            text.stylize("bold reverse" if number == self._found else "reverse dim", start, end)
        if find.has_class("open"):
            find.border_title = (
                "Find in message" if not term
                else f"{self._found + 1} of {len(matches)}" if matches else "Not found"
            )
        self.query_one("#message", Static).update(text)

    def _matches(self, term: str) -> list[tuple[int, int]]:
        if not term:
            return []
        return [m.span() for m in re.finditer(re.escape(term), self.page.plain, re.IGNORECASE)][:2000]

    def _line_of(self, offset: int) -> int:
        """The screen line where a position in the text ends up after wrapping."""
        message = self.query_one("#message", Static)
        before = Content(self.page.plain[:offset])
        return max(0, before.get_height(message.styles.get_rules(), max(1, message.content_size.width)) - 1)

    def _reveal(self, offset: int, margin: int = 0) -> None:
        reader = self.query_one("#reader")
        reader.scroll_to(y=max(0, self._line_of(offset) - margin), animate=False, force=True, immediate=True)

    # --- messages in the conversation ---

    def _current(self) -> int:
        """The message at the top of the view."""
        page, scroll = self.page, self.query_one("#reader").scroll_offset.y
        if self._place and self._place[1] == scroll:
            return min(self._place[0], len(page.emails) - 1)
        current = 0
        for i, start in enumerate(page.starts):
            if self._line_of(start) <= scroll + 1:
                current = i
        return current

    def _go_to(self, index: int) -> None:
        def arrive() -> None:
            if self.page:
                self._reveal(self.page.starts[index])
                self._place = (index, self.query_one("#reader").scroll_offset.y)

        self._paint()
        self._place = (index, self.query_one("#reader").scroll_offset.y)
        self.call_after_refresh(arrive)

    def action_message_step(self, step: int) -> None:
        if not (page := self._open_page()):
            return
        index = self._current() + step
        if not 0 <= index < len(page.emails):
            self.notify("This is the oldest message" if step > 0 else "This is the newest message", timeout=2)
            return
        page.unfolded.add(index)
        self._go_to(index)

    def action_unfold(self, index: int) -> None:
        if self.page and index < len(self.page.emails):
            self.page.unfolded.add(index)
            self._go_to(index)

    def action_quotes(self) -> None:
        if not (page := self._open_page()):
            return
        if not page.foldable:
            self.notify("Nothing is folded in this message", timeout=2)
            return
        index = self._current()
        away = self.query_one("#reader").scroll_offset.y - self._line_of(page.starts[index])
        page.quotes = not page.quotes
        self._paint()
        if index:  # what's above may have changed height
            self.call_after_refresh(lambda: self.page and self._reveal(page.starts[index], -away))

    # --- focus mode and find ---

    def leave_reader_mode(self) -> bool:
        """Escape closes the find bar or focus mode before anything else."""
        if self.query_one(FindInput).has_class("open"):
            self.action_close_find()
        elif self.has_class("focus-mode") and self.has_class("reading"):
            self.action_focus_mode()
        else:
            self.remove_class("focus-mode")
            return False
        return True

    def action_focus_mode(self) -> None:
        if self._open_page():
            self.add_class("reading")
            self.toggle_class("focus-mode")
            self.query_one("#reader").focus()

    def action_find(self) -> None:
        if self._open_page():
            self.add_class("reading")
            find = self.query_one(FindInput)
            find.add_class("open")
            find.focus()
            find.select_all()
            self._found = 0
            self._paint()

    def action_close_find(self) -> None:
        self.query_one(FindInput).remove_class("open")
        self.query_one("#reader").focus()
        if self.page:
            self._go_to(self._current())

    def action_find_step(self, step: int) -> None:
        if self.page and (matches := self._matches(self.query_one(FindInput).value.strip())):
            self._found = (self._found + step) % len(matches)
            self._show_match()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "find" and event.input.has_class("open") and self.page:
            self._found = 0
            self._show_match()

    def _show_match(self) -> None:
        self._paint()
        matches = self._matches(self.query_one(FindInput).value.strip())
        if matches:
            end = matches[self._found][1]
            self.call_after_refresh(lambda: self.page and self._reveal(end, 5))

    # --- links, codes and safety ---

    def action_link(self, digit: int) -> None:
        if self.page and digit and self.page.links:
            self._ask_link(digit)

    def _ask_link(self, number: int) -> None:
        misleading = {}
        for report in self.page.reports:
            misleading |= report.misleading
        self.app.push_screen(LinkScreen(self.page.links, number, misleading))

    @work(exclusive=True, group="pick")
    async def action_links(self) -> None:
        if not self.page or not self.page.links:
            self.notify("No links in the open message")
            return
        # Lead with the real host, so a misleading label can't hide it.
        rows = [
            f"{number}. {web.show_host(url)}  {label or url}"[:200]
            for number, (label, url) in enumerate(self.page.links, 1)
        ]
        index = await self.app.push_screen_wait(Pick("Open a link in your browser", rows))
        if index is not None and self.page:
            self._ask_link(index + 1)

    def action_copy_code(self) -> None:
        if not (page := self._open_page()):
            return
        code = page.codes[self._current()] or page.code()
        if not code:
            self.notify("No one-time code in this message")
            return
        self.app.copy_to_clipboard(bare(code))
        self.notify(f"Copied {bare(code)}", timeout=3, markup=False)

    def action_xray(self) -> None:
        if page := self._open_page():
            index = self._current()
            self.app.push_screen(XrayScreen(page.emails[index], page.reports[index]))

    # --- saving ---

    @work(exclusive=True, group="pick")
    async def action_save_message(self) -> None:
        from gmail_tui.tui.screens.inbox import save_attachment

        if not (page := self._open_page()):
            return
        email = page.emails[self._current()]
        choice = await self.app.push_screen_wait(Pick(
            "Save this message", ["Original message (.eml)", "Readable text (.md)"],
        ))
        if choice is None:
            return
        folder = Path(self.app.cfg["downloads"]).expanduser()
        try:
            item = await in_thread(export.to_markdown if choice else export.to_eml, email)
            path = await in_thread(save_attachment, item, folder)
        except OSError as error:
            self.notify(str(error), severity="error", timeout=8, markup=False)
            return
        self.notify(f"Saved to {path}", markup=False)
