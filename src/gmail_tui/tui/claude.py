"""Opens Claude Code next to the app, with the mail tools."""

import os
import shutil
import subprocess

from textual.app import SuspendNotSupported

from gmail_tui.assistant import launch
from gmail_tui.config import save_config
from gmail_tui.tui.screens.dialogs import Confirm

EXPLAIN = (
    "Open Claude Code with your mail?\n\n"
    "Mail it reads is sent to Anthropic, under your own Claude login. It can read and search "
    "all your accounts, save drafts, and tidy the inbox after asking you each time.\n\n"
    "It can't send mail, delete it for good, or use anything else on this computer."
)


def opened_in(screen) -> dict | None:
    """The conversation that is open, as the mail tools look it up."""
    if not getattr(screen, "emails", None) or not getattr(screen, "opened", None):
        return None
    source = screen._open_source()
    return {"account": source.email, "folder": source.folder, "thread": source.thread.key}


def terminal() -> str | None:
    """A way to open a second window, where there is a desktop."""
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        return shutil.which("xdg-terminal-exec")
    return None


async def ask_claude(app) -> None:
    claude = launch.program()
    if not claude:
        app.notify(
            "Install it from code.claude.com, sign in, and try again.", title="Claude Code isn't installed",
            severity="warning", timeout=8,
        )
        return
    if not (app.cfg["assistant"]["allowed"] or app.is_demo):
        if not await app.push_screen_wait(Confirm(EXPLAIN, "Open Claude Code")):
            return
        app.cfg["assistant"]["allowed"] = True
        try:
            save_config({"assistant": {"allowed": True}})
        except OSError:
            pass  # it asks again next time
    opened = None if app.is_demo else opened_in(app.screen)
    command, folder = launch.command(claude, opened, app.is_demo), launch.folder()
    if app.is_demo:
        app.notify("In the demo, Claude gets its own copy of the made-up mailbox.", timeout=8)
    if window := terminal():
        try:
            subprocess.Popen(
                [window, *command], cwd=folder, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            app.notify(f"Couldn't open a window: {error}", severity="error", markup=False)
        return
    if app.sender.active or app.pending:
        app.notify("Changes are still on their way. Try again in a moment.")
        return
    try:
        with app.suspend():
            subprocess.run(command, cwd=folder)
    except (SuspendNotSupported, OSError) as error:
        app.notify(f"Couldn't start Claude Code: {error}", severity="error", markup=False)
