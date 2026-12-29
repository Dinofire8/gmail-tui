import json
import time

import pytest
from fake_imap import ServerClient
from mcp import Client, MCPError
from mcp.types import ElicitResult

from gmail_tui import accounts, autopilot, drafts, later
from gmail_tui.accounts import Account
from gmail_tui.assistant import launch
from gmail_tui.assistant.mailbox import Mailbox, NotPossible, hide_secrets
from gmail_tui.assistant.server import make_server
from gmail_tui.models import Email
from gmail_tui.tui.screens.dialogs import Confirm

ME = Account("me@example.com", "yahoo", signature="Robin")


@pytest.fixture
def mail():
    accounts.save_active(ME)
    client = ServerClient(ME)
    for n in range(3):
        client.server.add("Shop <shop@example.com>", f"sale {n}", List_Id="<shop.example.com>")
    client.server.add("Ann <ann@example.org>", "lunch?")
    client.server.add("Shop <shop@example.com>", "receipt", flags=["\\Flagged"])
    return client


@pytest.fixture
def box(mail):
    return Mailbox(lambda: {ME.email: mail})


def ids(box, *subjects):
    return [m["id"] for m in box.list_mail()["messages"] if m["subject"] in subjects]


class Person:
    """Answers the questions the server asks."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def __call__(self, context, params):
        self.asked.append(params.message)
        answer = self.answers.pop(0)
        if answer is None:
            return ElicitResult(action="cancel")
        return ElicitResult(action="accept", content={"approve": answer})


def words(result):
    return " ".join(c.text for c in result.content)


async def test_the_tools_and_nothing_that_sends(box):
    async with Client(make_server(box)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == set(launch.TOOLS)
    assert set(tools["organize"].input_schema["properties"]) == {"action", "ids", "move_to"}
    asking = {n for n, t in tools.items() if t.annotations.destructive_hint}
    assert asking == {"organize", "organize_senders"}
    assert not any(hasattr(box, name) for name in ("send", "delete"))


@pytest.mark.parametrize("mode", ["auto", "legacy"])  # the newest protocol, and the one before
async def test_nothing_changes_without_a_yes(box, mail, mode):
    person = Person(False, None, True)
    async with Client(make_server(box), elicitation_callback=person, mode=mode) as client:
        chosen = ids(box, "sale 0", "sale 1", "receipt")
        for _ in range(2):
            result = await client.call_tool("organize", {"action": "archive", "ids": chosen})
            assert result.is_error and "The user said no" in words(result)
            assert len(mail.server.boxes["INBOX"]) == 5 and not mail.server.boxes["Archive"]
        result = await client.call_tool("organize", {"action": "archive", "ids": chosen})
        assert not result.is_error, words(result)
        done = json.loads(words(result))
        assert mail.server.subjects("Archive") == ["sale 0", "sale 1"]
        assert "receipt" in mail.server.subjects("INBOX")
        assert "2 messages" in person.asked[0] and "shop@example.com" in person.asked[0]
        assert "1 starred will be left alone." in person.asked[0]
        [run] = autopilot.load(ME.email).log
        assert run.title == "Assistant: Archive" and len(run.items) == 2
        await client.call_tool("undo", {"undo_id": done["undo_id"]})
    assert len(mail.server.boxes["INBOX"]) == 5


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_program_that_cannot_ask_cannot_change(box, mail, mode):
    async with Client(make_server(box), mode=mode) as client:
        try:
            result = await client.call_tool("organize", {"action": "trash", "ids": ids(box, "sale 0")})
        except MCPError:
            pass
        else:
            assert result.is_error
    assert len(mail.server.boxes["INBOX"]) == 5


async def test_asked_again_if_the_mail_changed_meanwhile(box, mail):
    questions = []

    async def answer(context, params):
        questions.append(params.message)
        if len(questions) == 1:
            mail.server.add("Shop <shop@example.com>", "just in")
        return ElicitResult(action="accept", content={"approve": True})

    async with Client(make_server(box), elicitation_callback=answer) as client:
        result = await client.call_tool("organize_senders", {"action": "trash", "senders": ["shop@example.com"]})
    assert not result.is_error, words(result)
    assert "3 messages" in questions[0] and "4 messages" in questions[1]


def test_only_listed_mail_from_the_inbox(box, mail):
    with pytest.raises(NotPossible, match="List or search"):
        box.plan("archive", ["m99"])
    mail.server.add("a@example.com", "sent before", folder="Sent")
    [sent] = [m["id"] for m in box.list_mail(folder="sent")["messages"]]
    with pytest.raises(NotPossible, match="Only mail in the inbox"):
        box.plan("trash", [sent])
    with pytest.raises(NotPossible, match="can't be moved"):
        box.plan("move", ids(box, "sale 0"), "sent")
    chosen = ids(box, "sale 0")
    mail.server.validity["INBOX"] = "8"
    mail._selected = None
    with pytest.raises(Exception, match="changed on the server"):
        box.plan("trash", chosen)


def test_mail_starred_after_the_question_stays(box, mail):
    request = box.plan("trash", ids(box, "sale 0", "sale 1"))
    next(m for m in mail.server.boxes["INBOX"] if m.headers["Subject"] == "sale 0").flags.add("\\Flagged")
    assert box.carry_out(request)["changed"] == 1
    assert "sale 0" in mail.server.subjects("INBOX")


def test_whole_senders_and_snoozed_mail(box, mail):
    found, _ = mail.list_messages("INBOX", 10)
    [snoozed] = [m for m in found if m.subject == "sale 2"]
    book = later.Later(lambda text: None)
    from gmail_tui.models import Thread
    book.put(later.make_item(ME.email, later.SNOOZE, Thread(snoozed.thread_key, [snoozed]), time.time() + 9999))
    request = box.plan_senders("trash", ["SHOP@example.com"])
    assert len(request.items) == 2 and len(request.left) == 2
    box.carry_out(request)
    assert sorted(mail.server.subjects("INBOX")) == ["lunch?", "receipt", "sale 2"]
    assert box.survey()["senders"][0]["address"] == "shop@example.com"


def test_a_question_cannot_be_forged_by_a_subject(box, mail):
    mail.server.add("x@example.com", "hi\x1b[2J ok?")
    question = box.plan("archive", [m["id"] for m in box.list_mail()["messages"] if "ok?" in m["subject"]]).question
    assert "\x1b" not in question and len(question.splitlines()) == 2


def test_codes_and_links_are_hidden():
    email = Email(
        subject="Your sign-in code",
        body="Your sign-in code is 481 920.\nOr use https://bank.example.com/reset?token=abc123 now",
    )
    text = hide_secrets(email)
    assert "481" not in text and "abc123" not in text and "[link to bank.example.com]" in text


def test_a_code_in_the_subject_is_hidden(box, mail):
    mail.server.add("x@example.com", "Your sign-in code is 481920")
    assert not any("481920" in m["subject"] for m in box.list_mail()["messages"])


def test_drafts_are_saved_and_never_sent(box, mail, monkeypatch):
    monkeypatch.setattr(mail, "send", lambda *a: pytest.fail("sent"))
    monkeypatch.setattr(mail, "read_thread", lambda *a: (
        [Email(1, "lunch?", "Ann <ann@example.org>", ME.email, body="Noon?", message_id="<a@x>")], 0,
    ))
    result = box.save_draft("Yes, see you there.", reply_to=ids(box, "lunch?")[0])
    [saved] = drafts.drafts()
    assert result["to"] == ["ann@example.org"] and saved.state == drafts.DRAFT and not saved.send_at
    assert saved.draft.body.startswith("Yes, see you there.\n\n-- \nRobin\n") and "> Noon?" in saved.draft.body
    assert saved.draft.in_reply_to == "<a@x>" and saved.draft.subject == "Re: lunch?"
    box.save_draft("Hello", to="b@example.com\nBcc: c@example.com", subject="New\r\nline")
    assert "\n" not in drafts.drafts()[0].draft.to + drafts.drafts()[0].draft.subject


def test_suggested_rules_only_practice(box, mail):
    box.suggest_rule("from shop@example.com -> trash")
    [rule] = autopilot.load(ME.email).rules
    assert not rule.on and rule.move == "trash"
    with pytest.raises(NotPossible, match="already"):
        box.suggest_rule("from shop@example.com -> trash")


def test_command_keeps_everything_else_out(monkeypatch):
    command = launch.command("claude", {"account": "a", "folder": "INBOX", "thread": "1"})
    assert command[command.index("--tools") + 1] == "" and "--strict-mcp-config" in command
    server = json.loads(command[command.index("--mcp-config") + 1])["mcpServers"]["gmail-tui"]
    assert server["args"][-1] == "--mcp" and "INBOX" in server["env"]["GMAIL_TUI_OPENED"]
    assert not launch.guidance().startswith("---") and "can't do" in launch.guidance()


def test_setup_keeps_a_changed_skill(tmp_path, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(launch.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(launch, "program", lambda: "claude")
    monkeypatch.setattr(launch.subprocess, "run", lambda c: ran.append(c) or type("R", (), {"returncode": 0}))
    skill = tmp_path / ".claude/skills/gmail-tui/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("mine")
    assert launch.setup() == 0 and ran[0][:5] == ["claude", "mcp", "add", "--scope", "user"]
    assert skill.read_text() == launch.SKILL.read_text()
    assert skill.with_suffix(".md.old").read_text() == "mine"


async def test_opening_from_the_app_asks_once(monkeypatch):
    from test_tui import settle

    from gmail_tui.demo.app import DemoApp
    from gmail_tui.tui import claude

    started = []
    monkeypatch.setattr(launch, "program", lambda: "/bin/claude")
    monkeypatch.setattr(claude, "terminal", lambda: "/bin/term")
    monkeypatch.setattr(claude.subprocess, "Popen", lambda command, **more: started.append(command))
    app = DemoApp()
    app.is_demo = False
    async with app.run_test(size=(120, 40)) as pilot:
        await settle(pilot)
        await pilot.press("C")
        await settle(pilot)
        assert isinstance(app.screen, Confirm) and not started
        await pilot.press("escape")
        await settle(pilot)
        assert not started
        await pilot.press("C")
        await settle(pilot)
        await pilot.click("#confirm")
        await settle(pilot)
        assert len(started) == 1 and started[0][:2] == ["/bin/term", "/bin/claude"]
        await pilot.press("1")
        await pilot.pause(1)
        await pilot.press("enter")
        await pilot.pause(1)
        await pilot.press("C")
        await settle(pilot)
        assert len(started) == 2 and "INBOX" in " ".join(started[1])


def test_the_server_waits_for_a_restore(monkeypatch, capsys):
    from gmail_tui import instance, main
    from gmail_tui.assistant import server

    ran = []
    monkeypatch.setattr(server, "run", lambda demo=False: ran.append(demo))
    with instance.alone() as free, pytest.raises(SystemExit) as stopped:
        assert free
        main(["--mcp"])
    said = capsys.readouterr()
    assert stopped.value.code == 1 and not ran and "restored" in said.err and not said.out
    with pytest.raises(SystemExit) as stopped:
        main(["--mcp"])
    assert stopped.value.code == 0 and ran == [False]
