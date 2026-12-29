from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Header, Input, Label, OptionList, Static, TextArea

from gmail_tui.templates import Template, load_templates, save_templates
from gmail_tui.tui.screens.dialogs import Confirm
from gmail_tui.writing import BLANK

PLACEHOLDERS = (
    "Filled in for you: {name} {fullname} {me} {email} {date} {today} {time}. "
    "Any other {word} is a blank to complete while writing."
)


def read_templates(screen: Screen) -> list[Template] | None:
    try:
        return load_templates()
    except ValueError as error:
        screen.notify(str(error), severity="error", timeout=10, markup=False)
        return None


def preview(item: Template) -> Text:
    text = Text()
    if item.subject:
        text.append("Subject: ", "dim")
        text.append(f"{item.subject}\n\n")
    text.append(item.body)
    text.highlight_regex(BLANK, "bold reverse")
    return text


class PickSnippet(ModalScreen[Template | None]):
    BINDINGS = [
        ("escape", "dismiss(None)", "Cancel"),
        ("e", "manage", "Edit snippets"),
        ("j", "step(1)", "Down"),
        ("k", "step(-1)", "Up"),
    ]
    DEFAULT_CSS = """
    PickSnippet #snippet-preview {
        height: auto; max-height: 14; margin: 1 0; padding: 0 1; border-left: thick $accent;
    }
    PickSnippet .dialog OptionList { max-height: 8; }
    """

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Insert a snippet")
            yield OptionList()
            yield Static(id="snippet-preview")
            yield Label("Enter: insert   e: add or edit snippets   Esc: cancel")

    def on_screen_resume(self) -> None:
        self.items = read_templates(self) or []
        options = self.query_one(OptionList)
        options.clear_options()
        options.add_options([Content(t.name) for t in self.items])
        if self.items:
            options.highlighted = 0
        else:
            self.query_one("#snippet-preview", Static).update("No snippets yet. Press e to add one.")
        options.focus()

    def action_step(self, step: int) -> None:
        options = self.query_one(OptionList)
        options.action_cursor_down() if step > 0 else options.action_cursor_up()

    def action_manage(self) -> None:
        self.app.push_screen(SnippetsScreen())

    @on(OptionList.OptionHighlighted)
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.items and event.option_index < len(self.items):  # not from before a reload
            self.query_one("#snippet-preview", Static).update(preview(self.items[event.option_index]))

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.items[event.option_index])


class SnippetsScreen(Screen):
    BINDINGS = [
        ("escape", "app.pop_screen", "Back"),
        ("a", "add", "Add"),
        ("e", "edit", "Edit"),
        ("d", "delete", "Delete"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="panes"):
            with Vertical(id="list-panel"):
                yield OptionList(id="thread-list")
            with VerticalScroll(id="reader"):
                yield Static(id="message")
        yield Footer(show_command_palette=False)

    def on_mount(self) -> None:
        self.title = "Snippets"
        self.query_one("#list-panel").border_title = "Snippets"

    def on_screen_resume(self) -> None:
        self._reload()

    def _reload(self) -> None:
        self.items = read_templates(self)
        options = self.query_one(OptionList)
        index = options.highlighted or 0
        options.clear_options()
        options.add_options([Content(t.name) for t in self.items or []])
        if self.items:
            options.highlighted = min(index, len(self.items) - 1)
        else:
            self.query_one("#message", Static).update("No snippets. Press a to add one.")
        options.focus()

    @on(OptionList.OptionHighlighted)
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self.items and event.option_index < len(self.items):  # not from before a reload
            self.query_one("#message", Static).update(preview(self.items[event.option_index]))

    @on(OptionList.OptionSelected)
    def _picked(self) -> None:
        self.action_edit()

    def _write(self) -> None:
        try:
            save_templates(self.items)
        except OSError as error:
            self.notify(f"Couldn't save: {error}", severity="error", markup=False)

    @work(exclusive=True)
    async def action_add(self) -> None:
        if self.items is None:  # don't replace a file that can't be read
            return
        if item := await self.app.push_screen_wait(EditSnippet(Template("", ""))):
            self.items.append(item)
            self._write()
            self._reload()

    @work(exclusive=True)
    async def action_edit(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is None or not self.items:
            return
        if item := await self.app.push_screen_wait(EditSnippet(self.items[index])):
            self.items[index] = item
            self._write()
            self._reload()

    @work(exclusive=True)
    async def action_delete(self) -> None:
        index = self.query_one(OptionList).highlighted
        if index is None or not self.items:
            return
        name = self.items[index].name
        if await self.app.push_screen_wait(Confirm(f"Delete the snippet “{name}”?", "Delete")):
            del self.items[index]
            self._write()
            self._reload()


class EditSnippet(Screen[Template | None]):
    BINDINGS = [("ctrl+s", "save", "Save"), ("escape", "close", "Back")]
    DEFAULT_CSS = """
    EditSnippet TextArea { height: 1fr; }
    EditSnippet #snippet-help { padding: 0 1; color: $text-muted; }
    """

    def __init__(self, item: Template) -> None:
        super().__init__()
        self.item = item

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(classes="field"):
            yield Label("Name")
            yield Input(self.item.name, placeholder="Shown in the list", id="snippet-name")
        with Horizontal(classes="field"):
            yield Label("Subject")
            yield Input(
                self.item.subject, placeholder="Optional; used if the message has none",
                id="snippet-subject",
            )
        yield TextArea(self.item.body, id="snippet-body")
        yield Static(PLACEHOLDERS, id="snippet-help", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Edit snippet" if self.item.name else "New snippet"

    def _entered(self) -> Template:
        return Template(
            self.query_one("#snippet-name", Input).value.strip(),
            self.query_one(TextArea).text,
            self.query_one("#snippet-subject", Input).value.strip(),
        )

    def action_save(self) -> None:
        item = self._entered()
        if not item.name or not item.body.strip():
            self.notify("Give the snippet a name and some text.", severity="error")
            self.query_one("#snippet-body" if item.name else "#snippet-name").focus()
            return
        self.dismiss(item)

    @work(exclusive=True)
    async def action_close(self) -> None:
        if self._entered() == self.item or await self.app.push_screen_wait(
            Confirm("Discard your changes?", "Discard")
        ):
            self.dismiss(None)
