import threading
import time

import pytest
from test_tui import App, FakeClient, settle
from textual.widgets import Input, OptionList, Select, Static, Switch, TextArea

from gmail_tui import accounts, config, drafts, outbox, templates
from gmail_tui.accounts import Account
from gmail_tui.client import MailError, MaybeSent
from gmail_tui.compose import Draft
from gmail_tui.drafts import Saved
from gmail_tui.models import Attachment
from gmail_tui.templates import Template
from gmail_tui.tui.screens.choice import Choice
from gmail_tui.tui.screens.compose import ComposeScreen
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.saved import DraftsScreen, OutboxScreen
from gmail_tui.tui.screens.send_later import SendLater
from gmail_tui.tui.screens.snippets import EditSnippet, PickSnippet, SnippetsScreen
from gmail_tui.tui.sending import SendBar

ME = "me@example.com"


class Client(FakeClient):
    error = None
    in_sent = False

    def send(self, message):
        self.sent.append(message)
        if self.error:
            raise self.error

    def was_sent(self, message_id):
        self.calls.append(("was_sent", message_id))
        return self.in_sent


class WritingApp(App):
    def make_client(self, account, secret=None):
        return Client(account, secret)


@pytest.fixture
async def pilot():
    accounts.save_active(Account(ME, "gmail", name="Mel"))
    app = WritingApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        yield pilot


async def until(pilot, check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "timed out"
        await pilot.pause(0.05)
    await pilot.pause(0.05)


def store(state=drafts.DRAFT, send_at=0.0, account=ME, subject="Plans", body="See you then."):
    draft = Draft("Sam Lee <sam@example.com>", subject=subject, body=body)
    with drafts.create() as held:
        held.save(Saved(account, draft, state, send_at, "<id@example.com>", saved_at=time.time()))
        return held.id


def states():
    return [s.state for s in drafts.saved_messages()]


async def write(pilot, body="See you then.", **draft):
    fields = {"to": "sam@example.com", "subject": "Plans", **draft}
    pilot.app.push_screen(ComposeScreen(Draft(**fields)))
    await settle(pilot)
    pilot.app.screen.query_one(TextArea).insert(body)
    await pilot.pause()
    return pilot.app.screen


# --- drafts ---


async def test_autosaves_without_leaving(pilot):
    files = [Attachment("a.txt", "text/plain", b"hi")]
    screen = await write(
        pilot, attachments=files, in_reply_to="<1@x>", references="<0@x> <1@x>"
    )
    await until(pilot, drafts.drafts)
    # What a crash at this moment would leave behind:
    [saved] = drafts.drafts()
    assert saved.draft.body == "See you then." and saved.files == ["a.txt"]
    assert saved.draft.in_reply_to == "<1@x>" and saved.draft.references == "<0@x> <1@x>"
    assert "Draft saved" in str(screen.query_one("#compose-status", Static).content)
    screen.query_one(TextArea).insert("!")
    await until(pilot, lambda: drafts.drafts()[0].draft.body == "See you then.!")
    assert len(drafts.drafts()) == 1


async def test_resume_edit_and_delete(pilot):
    ident = store()
    await pilot.press("D")
    await settle(pilot)
    assert isinstance(pilot.app.screen, DraftsScreen)
    await pilot.press("enter")
    await settle(pilot)
    screen = pilot.app.screen
    assert isinstance(screen, ComposeScreen) and screen.query_one("#subject", Input).value == "Plans"
    assert drafts.hold(ident) is None  # nobody else can change it meanwhile
    screen.query_one("#subject", Input).value = "Other"
    await pilot.pause()
    screen.query_one("#subject", Input).value = "Plans"
    await pilot.press("escape")
    await settle(pilot)
    assert isinstance(pilot.app.screen, DraftsScreen) and len(drafts.drafts()) == 1
    await pilot.press("d")
    await settle(pilot)
    await pilot.click("#confirm")
    await settle(pilot)
    assert drafts.saved_messages() == []


async def test_reverted_and_discarded_messages_leave_nothing(pilot):
    screen = await write(pilot)
    await until(pilot, drafts.drafts)
    screen.query_one(TextArea).text = ""
    await pilot.press("escape")
    await settle(pilot)
    assert drafts.saved_messages() == []
    await write(pilot)
    await until(pilot, drafts.drafts)
    await pilot.press("f8")
    await settle(pilot)
    await pilot.click("#confirm")
    await settle(pilot)
    assert isinstance(pilot.app.screen, HomeScreen) and drafts.saved_messages() == []


async def test_draft_that_cannot_be_saved_asks_before_closing(pilot, monkeypatch):
    def full(*_):
        raise OSError("disk full")

    await write(pilot)
    monkeypatch.setattr(drafts, "write_private", full)
    await pilot.press("escape")
    await settle(pilot)
    assert not isinstance(pilot.app.screen, (ComposeScreen, HomeScreen))
    await pilot.press("escape")
    await settle(pilot)
    assert isinstance(pilot.app.screen, ComposeScreen)
    await pilot.press("ctrl+s")  # can't be queued either, so it stays open
    await settle(pilot)
    assert isinstance(pilot.app.screen, ComposeScreen) and pilot.app.client.sent == []


# --- undo and sending ---


async def test_undo_reopens_the_same_message(pilot):
    files = [Attachment("a.txt", "text/plain", b"hi")]
    screen = await write(pilot, cc="Bo <bo@example.com>", attachments=files, in_reply_to="<1@x>")
    screen.query_one(TextArea).move_cursor((0, 4))
    await pilot.press("ctrl+g")
    before = screen._current()
    await pilot.press("ctrl+s")
    await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
    await until(pilot, lambda: pilot.app.screen.query(SendBar))
    bar = str(pilot.app.screen.query_one(SendBar).content)
    assert "Sending in" in bar and "“Plans”" in bar and "Ctrl+Z" in bar
    assert states() == [outbox.QUEUED]
    await pilot.press("ctrl+z")
    await settle(pilot)
    again = pilot.app.screen
    assert isinstance(again, ComposeScreen) and again._current() == before
    assert again.query_one(TextArea).cursor_location == (0, 4)
    assert states() == [drafts.DRAFT] and pilot.app.sender.items == []
    await pilot.pause(0.6)
    assert not pilot.app.screen.query(SendBar) and pilot.app.client.sent == []


async def test_countdown_ends_in_one_send(pilot):
    pilot.app.cfg["compose"]["undo_seconds"] = 1
    await write(pilot)
    await pilot.press("ctrl+s", "ctrl+s", "ctrl+s")
    await settle(pilot)
    assert pilot.app.client.sent == [] and states() == [outbox.QUEUED]
    await until(pilot, lambda: pilot.app.client.sent)
    await pilot.pause(1.2)
    [message] = pilot.app.client.sent
    assert message["To"] == "sam@example.com" and drafts.saved_messages() == []


async def test_undo_is_too_late_while_sending(pilot):
    gate = threading.Event()
    app, original = pilot.app, pilot.app.client.send
    app.client.send = lambda message: (gate.wait(5), original(message))[1]
    app.cfg["compose"]["undo_seconds"] = 0
    await write(pilot)
    await pilot.press("ctrl+s")
    await until(pilot, lambda: states() == [outbox.SENDING])
    await pilot.press("ctrl+z")
    await app.sender.refresh()
    app.sender.tick()
    await settle(pilot)
    assert isinstance(app.screen, HomeScreen)
    gate.set()
    await until(pilot, lambda: not drafts.saved_messages())
    assert len(app.client.sent) == 1


@pytest.mark.parametrize("error, state", [
    (MailError("refused"), outbox.FAILED), (MaybeSent("broke"), outbox.UNSURE),
])
async def test_trouble_waits_in_the_outbox(pilot, error, state):
    app = pilot.app
    app.client.error = error
    app.cfg["compose"]["undo_seconds"] = 0
    await write(pilot)
    await pilot.press("ctrl+s")
    await until(pilot, lambda: states() == [state])
    await pilot.pause(1.2)
    assert len(app.client.sent) == 1  # not retried
    assert "1 needs attention" in str(app.screen.query_one("#menu", OptionList).get_option("outbox").prompt)
    app.client.error = None
    await pilot.press("O")
    await settle(pilot)
    await pilot.press("s")
    await settle(pilot)
    if state == outbox.UNSURE:
        assert isinstance(app.screen, Choice) and len(app.client.sent) == 1
        await pilot.click("#send")
    await until(pilot, lambda: not drafts.saved_messages())
    first, second = app.client.sent
    assert first["Message-ID"] == second["Message-ID"]


async def test_other_account_sends_its_own_mail(pilot):
    accounts.save_active(Account("other@example.com", "yahoo"))
    made = []
    make = pilot.app.make_client
    pilot.app.make_client = lambda account: made.append(make(account)) or made[-1]
    store(outbox.QUEUED, time.time(), account="other@example.com")
    await pilot.app.sender.refresh()
    await until(pilot, lambda: not drafts.saved_messages())
    assert pilot.app.client.sent == [] and made[0].sent[0]["From"] == "other@example.com"


# --- starting and quitting ---


async def test_start_after_a_crash_and_a_missed_time():
    accounts.save_active(Account(ME, "gmail"))
    store(outbox.SENDING)
    store(outbox.QUEUED, time.time() - 7200, subject="Missed")
    app = WritingApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        assert sorted(states()) == [outbox.QUEUED, outbox.UNSURE]
        await pilot.pause(1)
        assert app.client.sent == []  # the late one can still be stopped
        assert "Missed" in str(app.screen.query_one(SendBar).content)
        await pilot.press("O")
        await settle(pilot)
        app.client.in_sent = True
        await pilot.press("c")
        await settle(pilot)
        assert ("was_sent", "<id@example.com>") in app.client.calls
        await pilot.click("#remove")
        await settle(pilot)
        assert states() == [outbox.QUEUED]


@pytest.mark.parametrize("answer, sent", [("quit", 0), ("send", 1)])
async def test_quit_explains_and_obeys(pilot, answer, sent):
    app = pilot.app
    store(outbox.QUEUED, time.time() + 86400, subject="Later")
    await app.sender.refresh()
    await write(pilot)
    await pilot.press("ctrl+s")
    await until(pilot, lambda: isinstance(app.screen, HomeScreen))
    await pilot.press("ctrl+q")
    await settle(pilot)
    assert isinstance(app.screen, Choice)
    question = app.screen.question
    assert "“Plans” is about to be sent" in question and "“Later” is scheduled" in question
    assert "next time you open it" in question
    await pilot.press("escape")
    await settle(pilot)
    assert app.is_running and app.client.sent == []
    await pilot.press("ctrl+q")
    await settle(pilot)
    await pilot.click(f"#{answer}")
    await settle(pilot)
    assert not app.is_running and len(app.client.sent) == sent
    assert states() == [outbox.QUEUED] * (2 - sent)


# --- send later ---


async def test_send_later_preview_and_schedule(pilot):
    await write(pilot)
    await pilot.press("ctrl+l")
    await settle(pilot)
    assert isinstance(pilot.app.screen, SendLater)
    await pilot.press(*"soon", "enter")
    preview = pilot.app.screen.query_one("#when-preview", Static)
    assert preview.has_class("error") and isinstance(pilot.app.screen, SendLater)
    pilot.app.screen.query_one("#when", Input).value = "in 2 hours"
    await pilot.pause()
    assert "in 2 hours" in str(preview.content) and "→" in str(preview.content)
    await pilot.press("enter")
    await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
    [saved] = outbox.outbox()
    assert abs(saved.send_at - time.time() - 7200) < 10
    assert not pilot.app.screen.query(SendBar)
    await pilot.press("O")
    await settle(pilot)
    assert isinstance(pilot.app.screen, OutboxScreen)
    await pilot.press("t")
    await settle(pilot)
    pilot.app.screen.query_one("#when", Input).value = "in 3 days"
    await pilot.press("enter")
    await settle(pilot)
    assert outbox.outbox()[0].send_at - time.time() > 2 * 86400
    await pilot.press("x")
    await settle(pilot)
    assert states() == [drafts.DRAFT] and pilot.app.client.sent == []


# --- checks and snippets ---


async def test_checks_ask_but_do_not_block(pilot):
    pilot.app.cfg["compose"]["undo_seconds"] = 0
    await write(pilot, "The file is attached.", subject="")
    await pilot.press("ctrl+s")
    await settle(pilot)
    assert isinstance(pilot.app.screen, Choice)
    assert "“attached”" in pilot.app.screen.question and "subject" in pilot.app.screen.question
    await pilot.press("enter")  # the safe answer has the focus
    await settle(pilot)
    assert isinstance(pilot.app.screen, ComposeScreen)
    await pilot.press("ctrl+s")
    await settle(pilot)
    await pilot.click("#send")
    await until(pilot, lambda: pilot.app.client.sent)


async def test_snippet_fills_and_walks_through_blanks(pilot):
    templates.save_templates([Template("Ask", "Hi {name}, {what} by {when}?", "About {what}")])
    screen = await write(pilot, "", to="Sam Lee <sam@example.com>", subject="")
    await pilot.press("ctrl+t")
    await settle(pilot)
    assert isinstance(pilot.app.screen, PickSnippet)
    await pilot.press("enter")
    await settle(pilot)
    body = screen.query_one(TextArea)
    assert body.text == "Hi Sam, {what} by {when}?" and body.selected_text == "{what}"
    assert screen.query_one("#subject", Input).value == "About {what}"
    await pilot.press(*"lunch", "ctrl+n", *"noon")
    assert body.text == "Hi Sam, lunch by noon?"


async def test_snippets_can_be_added_edited_and_deleted(pilot):
    pilot.app.push_screen(SnippetsScreen())
    await settle(pilot)
    await pilot.press("a")
    await settle(pilot)
    assert isinstance(pilot.app.screen, EditSnippet)
    pilot.app.screen.query_one("#snippet-name", Input).value = "[/x] New"
    pilot.app.screen.query_one(TextArea).text = "Hello [/bold]"
    await pilot.press("ctrl+s")
    await settle(pilot)
    assert templates.load_templates()[-1] == Template("[/x] New", "Hello [/bold]")
    count = len(templates.load_templates())
    await pilot.press("end", "enter")
    await settle(pilot)
    pilot.app.screen.query_one("#snippet-name", Input).value = "Renamed"
    await pilot.press("ctrl+s")
    await settle(pilot)
    assert templates.load_templates()[-1].name == "Renamed"
    await pilot.press("d")
    await settle(pilot)
    await pilot.click("#confirm")
    await settle(pilot)
    assert len(templates.load_templates()) == count - 1


async def test_markdown_is_off_unless_asked(pilot):
    pilot.app.cfg["compose"]["undo_seconds"] = 0
    for toggled in (False, True):
        await write(pilot, "**hi**")
        if toggled:
            await pilot.press("ctrl+g")
        await pilot.press("ctrl+s")
        await until(pilot, lambda: len(pilot.app.client.sent) == 1 + toggled)
    kinds = [m.get_content_type() for m in pilot.app.client.sent]
    assert kinds == ["text/plain", "multipart/alternative"]


async def test_ctrl_z_in_a_text_field_leaves_the_outbox_alone(pilot):
    await write(pilot)
    await pilot.press("ctrl+s")
    await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
    pilot.app.push_screen(ComposeScreen())
    await until(pilot, lambda: pilot.app.screen.query(SendBar))
    await pilot.pause(0.6)
    assert "click here" in str(pilot.app.screen.query_one(SendBar).content)
    await pilot.press("ctrl+z")
    await settle(pilot)
    assert states() == [outbox.QUEUED]
    await pilot.click(SendBar)
    await settle(pilot)
    assert states() == [drafts.DRAFT]
    assert pilot.app.screen.query_one("#subject", Input).value == "Plans"


async def test_settings_for_writing(pilot):
    await pilot.press("5")
    await settle(pilot)
    pilot.app.screen.query_one("#undo_seconds", Select).value = 30
    pilot.app.screen.query_one("#markdown", Switch).value = True
    await pilot.press("ctrl+s")
    await settle(pilot)
    assert config.load_config()[0]["compose"] == {"undo_seconds": 30, "markdown": True}
    pilot.app.push_screen(ComposeScreen())
    await settle(pilot)
    assert pilot.app.screen.markdown and not pilot.app.screen.edited
