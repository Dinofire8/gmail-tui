import mimetypes
from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.screen import Screen
from textual.suggester import SuggestFromList
from textual.widgets import Footer, Header, Input, Label, Static, TextArea

from gmail_tui.compose import Draft, build_message, with_signature
from gmail_tui.models import Attachment
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.tui.tasks import in_thread

MAX_ATTACHMENTS = 18 * 1024 * 1024  # both providers cap messages at 25 MB once encoded


class ComposeScreen(Screen):
    BINDINGS = [
        ("ctrl+s", "send", "Send"),
        ("escape", "close", "Discard"),
    ]

    def __init__(self, draft: Draft | None = None) -> None:
        super().__init__()
        self.draft = with_signature(draft or Draft(), self.app.account.signature)
        self.attachments = list(self.draft.attachments)
        self.sending = False

    def compose(self) -> ComposeResult:
        suggester = SuggestFromList(self.app.known_addresses, case_sensitive=False)
        yield Header()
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
        yield Footer()

    def on_mount(self) -> None:
        self.title = f"New message from {self.app.account.email}"
        self._show_attachments()
        self.query_one("#compose-body" if self.draft.to else "#to").focus()

    def _current(self) -> Draft:
        return Draft(
            to=self.query_one("#to", Input).value,
            cc=self.query_one("#cc", Input).value,
            subject=self.query_one("#subject", Input).value,
            body=self.query_one(TextArea).text,
            in_reply_to=self.draft.in_reply_to,
            references=self.draft.references,
            attachments=self.attachments,
        )

    @property
    def edited(self) -> bool:
        return self._current() != self.draft

    def _show_attachments(self) -> None:
        widget = self.query_one("#compose-attachments", Static)
        widget.display = bool(self.attachments)
        widget.update("Attached: " + ", ".join(a.filename for a in self.attachments))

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

    @work
    async def action_close(self) -> None:
        if self.sending:
            return
        if self.edited and not await self.app.push_screen_wait(
            Confirm("Discard this message?", "Discard")
        ):
            return
        self.dismiss()

    @work
    async def action_send(self) -> None:
        if self.sending:
            return
        self.sending = True
        client, app = self.app.client, self.app
        app.pending += 1
        try:
            message = build_message(app.account, self._current())
            self.notify("Sending…", timeout=2)
            warning = await in_thread(client.send, message)
        except Exception as error:
            self.notify(str(error), severity="error", timeout=10, markup=False)
            return
        finally:
            self.sending = False
            app.pending -= 1
        app.notify(warning or "Sent", severity="warning" if warning else "information", markup=False)
        app.run_worker(self._save_copy(app, client, message))
        self.dismiss()

    @staticmethod
    async def _save_copy(app, client, message) -> None:
        app.pending += 1
        try:
            await in_thread(client.save_sent, message)
        except Exception as error:
            app.notify(
                f"The message was sent, but no copy was saved in Sent: {error}",
                severity="warning", markup=False,
            )
        finally:
            app.pending -= 1
