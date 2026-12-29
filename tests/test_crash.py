import threading

from textual.widgets import Input, TextArea

from gmail_tui import config, crash, drafts, main
from gmail_tui.accounts import Account
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.compose import ComposeScreen

import pytest

SECRET = "sam@example.com wrote: the password is hunter2"
ME = Account("me@example.com", "gmail")


def fail(text=SECRET):
    letter = text  # a variable that Textual would print
    try:
        int(letter)
    except ValueError as error:
        raise KeyError(letter) from error


def caught():
    try:
        fail()
    except KeyError as error:
        return error


def test_log_says_where_and_nothing_private():
    path = crash.write(caught())
    text = path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert "builtins.ValueError" in text and "builtins.KeyError" in text and "test_crash.py:" in text
    for private in ("sam", "hunter2", "wrote", str(config.Path.home())):
        assert private not in text


def test_log_keeps_the_latest(monkeypatch):
    monkeypatch.setattr(crash, "KEEP", 3)
    for _ in range(5):
        crash.write(caught())
    assert crash.log_path().read_text().count(crash.MARK) == 3


def test_paths_inside_packages_are_shortened():
    assert crash._place(crash.__file__) == "gmail_tui/crash.py"
    assert crash._place(threading.__file__) == "threading.py"
    assert crash._place("/home/someone/private/thing.py") == "thing.py"


def test_loops_and_groups_end():
    error = ExceptionGroup("x", [caught(), OSError(13, SECRET)])
    error.__cause__ = error.exceptions[0]
    error.exceptions[0].__context__ = error
    assert "builtins.PermissionError 13" in "\n".join(crash.describe(error))


def test_guard(capsys):
    def in_thread():
        thread = threading.Thread(target=fail)
        thread.start()
        thread.join()
        fail()

    assert crash.guard(in_thread) == 1
    said = capsys.readouterr()
    assert str(crash.log_path()) in said.err and "hunter2" not in said.err + said.out
    assert crash.log_path().read_text().count(crash.MARK) == 2


def test_unwritable_log_is_shown_instead(monkeypatch, capsys):
    monkeypatch.setattr(crash, "write", lambda error: None)
    crash.guard(fail)
    assert "test_crash.py" in capsys.readouterr().err


@pytest.mark.parametrize("worker", [False, True])
async def test_crash_saves_the_draft(monkeypatch, worker, capsys):
    monkeypatch.setattr("gmail_tui.tui.screens.compose.AUTOSAVE", 60)
    monkeypatch.setattr(GmailApp, "make_client", lambda self, account, secret=None: None)
    from gmail_tui import accounts
    accounts.save_active(ME)
    app = GmailApp()

    async def broken():
        fail()

    with pytest.raises(Exception):
        async with app.run_test() as pilot:
            screen = ComposeScreen()
            await app.push_screen(screen)
            screen.query_one("#subject", Input).value = "Half written"
            screen.query_one("#compose-body", TextArea).text = "Dear"
            await pilot.pause()
            assert drafts.drafts() == []
            if worker:
                app.run_worker(broken())
            else:
                app.call_later(fail)
            await pilot.pause(0.3)
    [saved] = drafts.drafts()
    assert saved.draft.subject == "Half written" and saved.draft.body == "Dear"
    log = crash.log_path().read_text()
    assert "in fail" in log and "hunter2" not in log and "Half written" not in log
    assert app.return_code == 1
    app._print_error_renderables()
    shown = capsys.readouterr().err
    assert "drafts and unsent messages are safe" in shown and "hunter2" not in shown


def test_exit_code(monkeypatch):
    monkeypatch.setattr(GmailApp, "run", lambda self: fail())
    with pytest.raises(SystemExit) as stopped:
        main([])
    assert stopped.value.code == 1
