import pytest
from textual.widgets import Input, TextArea

from gmail_tui import accounts, config, drafts, launcher, mailto, main
from gmail_tui.accounts import Account
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.compose import ComposeScreen


def test_fields():
    link = mailto.parse(
        "MAILTO:sam@example.com,ana%40example.org?subject=Hi%20there&cc=bo@example.net"
        "&body=One%0D%0ATwo%20%26%20three&to=last+tag@example.com"
    )
    draft = link.draft
    assert draft.to == "sam@example.com,ana@example.org, last+tag@example.com"
    assert (draft.cc, draft.subject, draft.body) == ("bo@example.net", "Hi there", "One\nTwo & three")
    assert link.ignored == [] and "Check it" in link.note


def test_nothing_dangerous_gets_through():
    link = mailto.parse(
        "mailto:a@example.com?subject=x%0ABcc:%20evil@example.com%1b[31m&attach=/etc/passwd"
        "&attachment=~/.ssh/id_rsa&bcc=hidden@example.com&From=boss@example.com"
        "&In-Reply-To=1&body=%1b]52;c;x%07%E2%80%AEtext"
    )
    draft = link.draft
    assert draft.subject == "x Bcc: evil@example.com[31m" and draft.body == "]52;c;xtext"
    assert draft.attachments == [] and not draft.in_reply_to and not draft.cc
    assert link.ignored == ["an attachment", "hidden recipients", "another sender"]
    assert "hidden recipients" in link.note and "passwd" not in link.note


@pytest.mark.parametrize("link", [
    "http://example.com", "mailto:" + "a" * 200_000, "mailto:?subject=" + "a" * 3000,
])
def test_bad_links(link):
    with pytest.raises(ValueError):
        mailto.parse(link)


@pytest.mark.parametrize("link", ["mailto:", "mailto:?", "mailto:?&=&%zz=%zz", "mailto:%ff%00"])
def test_odd_links_are_harmless(link):
    assert mailto.parse(link).draft.body == ""


def test_bad_link_on_the_command_line(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["mailto:" + "a" * 200_000])
    assert stopped.value.code == 2 and "too long" in capsys.readouterr().err


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(GmailApp, "make_client", lambda self, account, secret=None: None)
    app = GmailApp()
    app.link = "mailto:sam@example.com?subject=Hi&body=Hello%20Sam&bcc=x@example.com"
    return app


async def test_link_opens_compose_and_saves_nothing(app):
    accounts.save_active(Account("me@example.com", "gmail", signature="Me"))
    async with app.run_test() as pilot:
        await pilot.pause(0.5)
        assert isinstance(app.screen, ComposeScreen)
        assert app.screen.query_one("#to", Input).value == "sam@example.com"
        assert app.screen.query_one("#compose-body", TextArea).text == "Hello Sam\n\n-- \nMe\n"
        assert any("hidden recipients" in n.message for n in app._notifications)
        await pilot.pause(1.2)
        assert drafts.saved_messages() == []
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert not isinstance(app.screen, ComposeScreen) and app.link == ""


async def test_link_waits_for_an_account(app):
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        assert app.link and not isinstance(app.screen, ComposeScreen)
        app.use_account(Account("me@example.com", "gmail"))
        app.pop_screen()
        await pilot.pause(0.3)
        assert isinstance(app.screen, ComposeScreen)


# --- the launcher ---


@pytest.fixture
def command(tmp_path, monkeypatch):
    path = tmp_path / "bin 100%" / "gmail-tui"
    path.parent.mkdir()
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    monkeypatch.setattr("sys.argv", [str(path)])
    return path


def test_install_and_remove(command, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["--install-desktop"])
    assert stopped.value.code == 0 and "xdg-mime default" in capsys.readouterr().out
    entry, icon = launcher.files()
    assert entry.is_relative_to(config.CONFIG_DIR.parent)  # not the real one
    text = entry.read_text()
    assert f'Exec="{str(command).replace("%", "%%")}" --in-terminal %u\n' in text
    assert "MimeType=x-scheme-handler/mailto;" in text and icon.read_text().startswith("<svg")
    assert not list(entry.parent.glob("*mimeapps*"))
    assert launcher.remove() == [entry, icon] and launcher.remove() == []


def test_awkward_path_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "a$(b)" / "gmail-tui"
    path.parent.mkdir()
    path.touch(0o755)
    monkeypatch.setattr("sys.argv", [str(path)])
    with pytest.raises(launcher.LauncherError):
        launcher.install()


def test_terminal_gets_a_link_no_shell_can_read(command, monkeypatch):
    link = "mailto:a@example.com?subject=$(touch x);`y`&body='\"%0A\u00e9"
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}" if name == "foot" else None)
    line = launcher.terminal_command(link)
    assert line[:3] == ["/bin/foot", str(command), "--link"] and len(line) == 4
    assert line[3].replace("-", "").replace("_", "").replace("=", "").isalnum()
    assert launcher.unpack(line[3]) == link
    assert launcher.terminal_command() == ["/bin/foot", str(command)]
    assert launcher.unpack("%%%") == ""
    monkeypatch.setenv("TERMINAL", "mine")
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    assert launcher.terminal_command()[0] == "/bin/xdg-terminal-exec"
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}" if name == "mine" else None)
    assert launcher.terminal_command()[:2] == ["/bin/mine", "-e"]


def test_no_terminal(command, monkeypatch, capsys):
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(SystemExit) as stopped:
        main(["--in-terminal", "mailto:a@example.com"])
    assert stopped.value.code == 1 and "TERMINAL" in capsys.readouterr().err


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completions(shell, capsys):
    import shutil
    import subprocess

    with pytest.raises(SystemExit):
        main(["--completions", shell])
    text = capsys.readouterr().out
    assert "doctor" in text and "install-desktop" in text
    if shutil.which(shell):
        done = subprocess.run([shell, "-n"], input=text, text=True, capture_output=True, timeout=20)
        assert done.returncode == 0, done.stderr
