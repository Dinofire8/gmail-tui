"""The last things to do when the app crashes."""

import time

from rich.text import Text

from gmail_tui import crash, drafts
from gmail_tui.drafts import DRAFT, Saved
from gmail_tui.tui.screens.compose import ComposeScreen


def save_drafts(app) -> bool:
    """Save what is being written, without waiting for anything. False if that failed."""
    safe = True
    for screen in app.screen_stack:
        if not isinstance(screen, ComposeScreen) or screen.finished:
            continue
        try:
            draft = screen._current()
            if draft == screen.stored or (screen.held is None and not screen.edited):
                continue
            if screen.held is None:
                screen.held = drafts.create()
            screen.held.save(Saved(
                screen.account.email, draft, DRAFT, cursor=screen.body.cursor_location,
                note=screen.saved.note if screen.saved else "", saved_at=time.time(),
            ))
        except Exception:  # the screen may be what broke
            safe = False
    return safe


def crashed(app, error: Exception) -> Text:
    """Note the crash and return what to show once the terminal is back to normal."""
    if not app.lasting:
        return Text(crash.explain(error, None, None))
    try:
        safe = save_drafts(app)
    except Exception:
        safe = False
    return Text(crash.explain(error, crash.write(error), safe))
