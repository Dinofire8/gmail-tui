import json
from datetime import datetime, timedelta

import pytest
from textual.widgets import Input, OptionList, Select

from gmail_tui import accounts, config, desktop, omarchy
from gmail_tui.accounts import Account
from gmail_tui.models import Summary
from gmail_tui.tui import keys
from gmail_tui.tui.screens import welcome
from gmail_tui.tui.screens.cheatsheet import CheatSheetScreen, PressKey
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.insights import InsightsScreen
from gmail_tui.tui.screens.saved import DraftsScreen
from gmail_tui.tui.screens.settings import SettingsScreen
from gmail_tui.tui.screens.welcome import WelcomeScreen

import fake_mailbox
from fake_mailbox import ME


class Mailbox(fake_mailbox.Mailbox):
    def move(self, folder, uids, key, role):
        self.move_batch(folder, uids, b"1", role)


class App(fake_mailbox.App):
    def make_client(self, account, secret=None):
        return Mailbox(account, secret)


async def settle(pilot, turns=6):
    for _ in range(turns):
        await pilot.pause(0.04)


def start(**settings):
    accounts.save_active(Account(ME, "gmail"))
    if settings:
        config.save_config(settings)
    return App()


# --- keys ---


def test_every_key_has_its_own_name():
    app = start()
    names = {}
    for group in keys.catalog(app):
        for entry in group.entries:
            assert names.setdefault(entry.id, entry.action) == entry.action
    assert names["mail.archive"] == "move('archive')" and names["home.inbox"] == "open('inbox')"


def test_shared_screens_are_listed_once_under_the_real_ones():
    sections = [g.section for g in keys.catalog(start())]
    assert "mail" in sections and len(sections) == len(set(sections))
    assert not {"split", "reader"} & set(sections)
    assert keys.screen_section(DraftsScreen()) in sections


def test_default_keys_are_fine():
    assert keys.problems(start(), {}) == []


def test_problems_are_explained():
    app = start()
    found = "\n".join(keys.problems(app, {
        "mail.archve": "y", "mail.reply": "e", "mail.star": "hyperdrive", "mail.trash": "tab",
        "mail.forward": "ctrl+q",
    }))
    assert "no action called mail.archve, maybe mail.archive?" in found
    assert "e is used for both" in found and "Archive (mail.archive)" in found
    assert "“hyperdrive” isn't a key" in found
    assert "Tab is needed" in found
    assert "Ctrl+Q is used for both" in found
    # Swapping two keys is no conflict, and neither is the same key on another screen.
    assert keys.problems(app, {"mail.archive": "r", "mail.reply": "e", "home.inbox": "e"}) == []


@pytest.mark.parametrize("key, text", [
    ("question_mark", "?"), ("ctrl+r", "Ctrl+R"), ("P", "P"), ("escape", "Esc"), ("f5", "F5"), ("enter", "Enter"),
])
def test_shown_keys(key, text):
    assert keys.shown(key) == text and keys.is_key(key)


async def test_custom_key_works_and_replaces_the_old_one():
    app = start(keys={"mail.archive": "b, ?", "mail.all-keys": "f1", "mail.nonsense": "q"})
    async with app.run_test(size=(120, 40)) as pilot:
        assert any("mail.nonsense" in n.message for n in app._notifications)
        await pilot.press("1")
        await settle(pilot)
        screen = app.screen
        count = len(screen.messages)
        await pilot.press("e")
        await settle(pilot)
        assert len(screen.messages) == count
        await pilot.press("b")
        await settle(pilot)
        assert len(screen.messages) < count
        await pilot.press("f1")
        await settle(pilot)
        assert isinstance(app.screen, CheatSheetScreen)


async def test_cheat_sheet_changes_and_resets_a_key():
    app = start()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("1")
        await settle(pilot)
        await pilot.press("question_mark", "slash", *"mail.archive", "enter", "enter")
        await settle(pilot)
        assert isinstance(app.screen, PressKey)
        await pilot.press("r")
        await settle(pilot)
        assert "already “Reply”" in str(app.screen.query_one("#press-warning").content)
        await pilot.press("b")
        await settle(pilot)
        assert json.loads(config.CONFIG_PATH.read_text())["keys"] == {"mail.archive": "b"}
        await pilot.press("e")
        await settle(pilot)
        await pilot.press("delete")
        await settle(pilot)
        assert json.loads(config.CONFIG_PATH.read_text())["keys"] == {} == app.cfg["keys"]
        await pilot.press("escape", "escape")
        await settle(pilot)
        assert isinstance(app.screen, MailScreen)


# --- palette ---


async def palette(pilot, text):
    await pilot.press("ctrl+p")
    await settle(pilot)
    for letter in text:
        await pilot.press("space" if letter == " " else letter)
    await settle(pilot, 12)
    options = pilot.app.screen.query_one("CommandList", OptionList)
    return [options.get_option_at_index(i).hit.text for i in range(options.option_count)]


async def test_palette_runs_actions_and_goes_places():
    app = start()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("1")
        await settle(pilot)
        mail = app.screen
        count = len(mail.messages)
        assert (await palette(pilot, "arch"))[0] == "Archive"
        await pilot.press("enter")
        await settle(pilot)
        assert app.screen is mail and len(mail.messages) < count

        assert "Go to folder: Trash" in await palette(pilot, "folder trash")
        await pilot.press("enter")
        await settle(pilot, 10)
        assert app.screen.folder.role == "trash"
        assert mail not in app.screen_stack

        assert (await palette(pilot, "insights"))[0] == "Go to Insights"
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, InsightsScreen)

        assert "Go to Home" in await palette(pilot, "home")
        await pilot.press("enter")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)


async def test_palette_sets_colors_and_shows_own_keys():
    app = start(keys={"home.settings": "f9"})
    async with app.run_test(size=(100, 40)) as pilot:
        assert await palette(pilot, "colors nord") == ["Colors: Nord"]
        await pilot.press("enter")
        await settle(pilot)
        assert app.theme == "nord"
        assert json.loads(config.CONFIG_PATH.read_text())["color_scheme"] == "nord"
        await palette(pilot, "settings")
        options = app.screen.query_one("CommandList", OptionList)
        assert "F9" in str(options.get_option_at_index(0).prompt)


async def test_switching_accounts_keeps_an_open_draft():
    accounts.save_active(Account("other@example.com", "yahoo"))
    app = start()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("3")
        await settle(pilot)
        assert isinstance(app.screen, ComposeScreen)
        app.screen.query_one("#compose-body").text = "Half a thought"
        assert await palette(pilot, "switch other") == ["Switch to other@example.com"]
        await pilot.press("enter")
        await settle(pilot, 15)
        assert app.account.email == ME and not isinstance(app.screen, ComposeScreen)
        await palette(pilot, "switch other")
        await pilot.press("enter")
        await settle(pilot, 15)
        assert app.account.email == "other@example.com" == app.screen.client.account.email


# --- Omarchy ---

COLORS = 'accent = "#7aa2f7"\nbackground = "#1a1b26"\nforeground = "#a9b1d6"\nred = "#f7768e"\n'


def omarchy_theme(text, name="colors.toml"):
    folder = omarchy.folders()[0] / "theme"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def test_omarchy_colors():
    assert not omarchy.available() and omarchy.load() is None and omarchy.stamp() is None
    omarchy_theme(COLORS + 'muted = "#1b1c27"\nlighter_background = "oops"\n')
    colors = omarchy.load()
    assert colors["primary"] == "#7AA2F7" and colors["error"] == "#F7768E"
    assert omarchy.contrast(*map(omarchy.Color.parse, (colors["background"], colors["text_muted"]))) >= 4
    omarchy_theme("not toml")
    assert omarchy.load() is None
    omarchy_theme('[colors.primary]\nbackground = "0x000000"\nforeground = "#ffffff"', "alacritty.toml")
    assert omarchy.load() is None  # only colors written the usual way
    omarchy_theme(
        '[colors.primary]\nbackground = "#000000"\nforeground = "#ffffff"\n[colors.normal]\nblue = "#5588ff"',
        "alacritty.toml",
    )
    assert omarchy.load()["primary"] == "#5588FF"


async def test_following_omarchy_live():
    omarchy_theme(COLORS)
    app = start(color_scheme="omarchy")
    async with app.run_test(size=(100, 40)) as pilot:
        assert app.current_theme.primary == "#7AA2F7"
        omarchy_theme(COLORS.replace("#7aa2f7", "#ff9e64") + "# longer")
        app._follow_omarchy()
        assert app.current_theme.primary == "#FF9E64"
        (omarchy.folders()[0] / "theme" / "colors.toml").unlink()
        app._follow_omarchy()  # in the middle of a switch
        assert app.current_theme.primary == "#FF9E64"
        app.apply_colors("nord", {})
        omarchy_theme(COLORS)
        app._follow_omarchy()
        assert app.theme == "nord"


@pytest.mark.parametrize("there", [True, False])
async def test_omarchy_is_offered_only_where_it_exists(there):
    if there:
        omarchy_theme(COLORS)
    app = start(color_scheme="omarchy")
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("5")
        await settle(pilot)
        assert app.screen.query_one("#scheme", Select).value == ("omarchy" if there else "purple")
        assert app.theme.startswith("omarchy-") == there


# --- notifications ---


def mail(uid, sender="Ann <ann@example.org>", subject="Hi", **more):
    return Summary(uid, sender, ME, subject, more.pop("date", datetime.now()), str(uid), unread=True, **more)


def test_notification_text():
    nasty = mail(1, "<b>Eve</b> & co <eve@example.org>", "<img src=x> $(reboot)\n--help")
    title, body = desktop.compose([nasty], "subject")
    assert title == "New mail" and "<" not in body and "&lt;img src=x&gt;" in body
    assert "img" not in desktop.compose([nasty], "sender")[1]
    title, body = desktop.compose([mail(i, f"P{i} <p{i}@example.org>") for i in range(6)], "subject")
    assert title == "6 new messages" and body == "P0, P1, P2 and 3 more"


def test_notify_send_gets_a_plain_argument_list(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "_run", calls.append)
    desktop.send("New mail", "--help; rm x")
    assert calls[0][0] == "notify-send" and calls[0][-3:] == ["--", "New mail", "--help; rm x"]


@pytest.mark.parametrize("hours, clock, quiet", [
    ("22:00-07:00", "23:30", True), ("22:00-07:00", "06:59", True), ("22:00-07:00", "07:00", False),
    ("12:00-13:00", "12:30", True), ("12:00-13:00", "13:30", False), ("", "03:00", False), ("25:00-99:00", "03:00", False),
])
def test_quiet_hours(hours, clock, quiet):
    assert desktop.is_quiet(hours, datetime.strptime(clock, "%H:%M")) is quiet


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop, "send", lambda title, body: calls.append((title, body)))
    return calls


async def test_new_mail_is_batched_and_told_once(sent, monkeypatch):
    app = start(notifications={"desktop": "sender", "quiet_hours": ""})
    async with app.run_test() as pilot:
        watch = app.mail_watch
        watch.look(ME, [mail(5)])  # only what was there already
        watch.look(ME, [mail(6), mail(5)])
        watch.look(ME, [mail(7, "Bo <bo@example.org>"), mail(6), mail(5)])
        watch.look(ME, [mail(8, date=datetime.now() - timedelta(days=9))])
        watch.flush()
        await settle(pilot)
        assert sent == [("2 new messages", "Ann, Bo")]
        watch.flush()
        app.cfg["notifications"]["quiet_hours"] = "00:00-23:59"
        monkeypatch.setattr(desktop, "is_quiet", lambda *_: True)
        watch.look(ME, [mail(9)])
        watch.flush()
        await settle(pilot)
        assert len(sent) == 1 and not watch.waiting


async def test_off_by_default_and_silent_while_looking(sent):
    app = start()
    async with app.run_test() as pilot:
        watch = app.mail_watch
        watch.look(ME, [mail(1)])
        watch.look(ME, [mail(2)])
        assert not watch.waiting
        app.cfg["notifications"] = {"desktop": "subject", "quiet_hours": ""}
        app.app_focus = False
        app.app_focus = True
        watch.look(ME, [mail(3)])
        watch.flush()
        await settle(pilot)
        assert sent == []


async def test_inbox_is_checked_from_any_screen(sent):
    app = start(notifications={"desktop": "sender", "quiet_hours": ""})
    async with app.run_test() as pilot:
        watch = app.mail_watch
        watch.tick()
        await settle(pilot)
        assert ME in watch.newest
        app.client.add("INBOX", "Cy <cy@example.org>", ME, "New", datetime.now(), unread=True)
        watch.looked = datetime.min
        watch.tick()
        await settle(pilot)
        watch.flush()
        await settle(pilot)
        assert sent == [("New mail", "Cy")]


async def test_notification_settings_are_checked_and_saved(monkeypatch):
    monkeypatch.setattr(desktop, "available", lambda: True)
    app = start()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.press("5")
        await settle(pilot)
        app.screen.query_one("#desktop", Select).value = "subject"
        app.screen.query_one("#quiet_hours", Input).value = "late"
        await pilot.press("ctrl+s")
        await settle(pilot)
        assert isinstance(app.screen, SettingsScreen)
        app.screen.query_one("#quiet_hours", Input).value = "23:00-06:30"
        await pilot.press("ctrl+s")
        await settle(pilot)
    assert json.loads(config.CONFIG_PATH.read_text())["notifications"] == {
        "desktop": "subject", "quiet_hours": "23:00-06:30",
    }


# --- welcome ---


async def test_welcome_tour_uses_the_keys_as_they_are():
    app = start(keys={"mail.archive": "b"})
    async with app.run_test(size=(80, 24)) as pilot:
        assert welcome.is_due()
        app.action_welcome()
        await settle(pilot)
        assert not welcome.is_due()
        text = ""
        while isinstance(app.screen, WelcomeScreen):
            text += str(app.screen.query_one("#welcome-card").content)
            await pilot.press("right")
            await settle(pilot, 2)
        assert "b   archive" in text and "Ctrl+P" in text
        assert isinstance(app.screen, HomeScreen)
