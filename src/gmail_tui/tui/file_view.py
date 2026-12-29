"""Drawing a preview, and what can be done with files wherever they're listed."""

from collections.abc import Callable, Iterable
from pathlib import Path

from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gmail_tui.accounts import Account
from gmail_tui.compose import Draft
from gmail_tui.models import Attachment
from gmail_tui.shelf import picture
from gmail_tui.shelf.files import readable_size
from gmail_tui.shelf.preview import Preview
from gmail_tui.tui.screens.compose import MAX_ATTACHMENTS, ComposeScreen
from gmail_tui.tui.screens.xray import palette
from gmail_tui.tui.tasks import in_thread


def fact_table(facts: Iterable[tuple[str, str]]) -> Table:
    table = Table.grid(padding=(0, 2, 0, 0))
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold")
    for name, value in facts:
        table.add_row(Text(name, "dim"), Text(value))
    return table


def warning_text(warnings: list[str], app) -> Text:
    color = Style.parse(palette(app)["warning"])
    return Text("\n").join(Text(f"⚠ {line}", color) for line in warnings)


def _sheet(rows: list[list[str]], columns: int, app) -> RenderableType:
    """A table with as many columns as fit, numbers to the right."""
    head, body = rows[0], rows[1:]
    chosen, used = [], 0
    for index in range(len(head)):
        width = min(30, max(1, *(len(row[index]) for row in rows[:50])))
        if chosen and used + width + 3 > columns:
            break
        chosen.append((index, width))
        used += width + 3
    table = Table(box=None, padding=(0, 2, 0, 0), header_style=f"bold {palette(app)['accent']}")
    for index, width in chosen:
        cells = [row[index].strip() for row in body if row[index].strip()]
        numbers = bool(cells) and all(any(c.isdigit() for c in v) and not any(c.isalpha() for c in v) for v in cells)
        table.add_column(
            Text(head[index]), justify="right" if numbers else "left", no_wrap=True,
            overflow="ellipsis", max_width=width,
        )
    for row in body:
        table.add_row(*(Text(row[index]) for index, _ in chosen))
    left = len(head) - len(chosen)
    if not left:
        return table
    return Group(table, Text(f"\n{left} more column{'' if left == 1 else 's'} to the right", "dim italic"))


def _list(rows: list[list[str]]) -> Table:
    table = Table.grid(padding=(0, 2, 0, 0))
    table.add_column(overflow="fold")
    table.add_column(justify="right", no_wrap=True)
    for name, size in rows:
        folder, slash, last = name.rpartition("/")
        table.add_row(Text.assemble((folder + slash, "dim"), last), Text(size, "dim"))
    return table


def _events(rows: list[list[str]]) -> Text:
    text = Text()
    for title, *about in rows:
        text.append(f"{title}\n", "bold")
        for line in about:
            text.append(f"{line}\n")
        text.append("\n")
    text.rstrip()
    return text


def draw(preview: Preview, app, columns: int, rows: int) -> list[RenderableType]:
    """The preview in that many characters, as things to put below each other."""
    parts: list[RenderableType] = []
    if preview.warnings:
        parts += [warning_text(preview.warnings, app), Text()]
    if preview.look == "picture":
        background = app.theme_variables.get("background", "#000000")[:7]
        parts.append(picture.draw(preview.picture, columns, rows, background))
    elif preview.look == "markdown":
        # Links are written out, so that none can hide where it goes.
        parts.append(Markdown(preview.text, hyperlinks=False))
    elif preview.look == "table":
        parts.append(_sheet(preview.rows, columns, app))
    elif preview.look == "files":
        parts.append(_list(preview.rows))
    elif preview.look == "events":
        parts.append(_events(preview.rows))
    elif preview.look == "text":
        parts.append(Text(preview.text))
    if preview.note:
        gap = [Text()] if preview.look != "facts" else []
        parts += [*gap, Text(preview.note, "dim italic")]
    return parts


# --- doing something with files ---


async def save_files(
    app, files: list[Callable[[], Attachment]], progress: Callable[[int], None] = lambda number: None
) -> bool:
    """Save files one by one, as they can be large. Each is a function that gets it."""
    from gmail_tui.tui.screens.inbox import save_attachment

    folder = Path(app.cfg["downloads"]).expanduser()
    saved: list[Path] = []
    try:
        for number, get in enumerate(files, 1):
            progress(number)
            saved.append(await in_thread(lambda get=get: save_attachment(get(), folder)))
    except Exception as error:
        done = f"Saved {len(saved)} of {len(files)} files, then stopped. " if saved else ""
        app.notify(f"{done}{error or type(error).__name__}", severity="error", timeout=8, markup=False)
        return False
    app.notify(f"Saved to {saved[0]}" if len(saved) == 1 else f"Saved {len(saved)} files in {folder}", markup=False)
    return True


def too_large(app, size: int) -> bool:
    if size > MAX_ATTACHMENTS:
        app.notify(
            f"That's {readable_size(size)}, and a message can hold {readable_size(MAX_ATTACHMENTS)}",
            severity="error",
        )
    return size > MAX_ATTACHMENTS


def forward_files(app, items: list[Attachment], account: Account) -> bool:
    """Start a new message with the files attached. Nothing is sent."""
    if too_large(app, sum(len(item.data) for item in items)):
        return False
    subject = items[0].filename if len(items) == 1 else f"{len(items)} files"
    app.push_screen(ComposeScreen(Draft(subject=subject, attachments=items), account=account))
    return True
