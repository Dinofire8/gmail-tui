from datetime import datetime

import pytest
from textual.widgets import Input, Static

from gmail_tui import accounts, export
from gmail_tui.accounts import Account
from gmail_tui.client import Folder
from gmail_tui.models import Email, Summary
from gmail_tui.reader import Reading, render_thread, split_body
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.screens.xray import LinkScreen, XrayScreen

HEAD = "Authentication-Results: mx.google.com; {auth}\r\nFrom: {sender}\r\nTo: me@example.com\r\n" \
    "Date: Mon, 05 Jan 2026 10:30:00 +0000\r\nSubject: {subject}\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"


def raw(html, sender="Sam Lee <sam@example.com>", subject="Plans", auth="dmarc=pass"):
    return (HEAD.format(auth=auth, sender=sender, subject=subject) + html).encode()


NEWEST = raw(
    "<h2>Trip plan</h2><p>Your verification code is <b>493201</b>.</p>"
    "<table><tr><th>Day<th>Place<th>Cost</tr><tr><td>Mon<td><a href='https://maps.example.com/a'>Harbour</a><td>$12.00"
    "<tr><td>Tuesday<td>Old town<td>$8.50</table>"
    "<ul><li>Bring <i>shoes</i><li>And a <a href='https://shop.example.com/hat?utm_source=mail&id=4&fbclid=zz'>hat</a></ul>"
    "<p>Sign in at <a href='https://evil.example.net/login'>www.paypal.com</a></p><p>Kind words "
    + "that go on and on " * 120 + "</p>"
    "<img src='https://t.example.net/o.gif' width=1 height=1><p>--<br>Sam<br>Example Ltd</p>"
    "<div>On Sun, 4 Jan 2026, Me wrote:<br></div><blockquote><p>Where are</p><p>we going?</p></blockquote>",
    subject="Re: Plans",
)
MIDDLE = raw("<p>Middle message about ferries</p>")
OLDEST = raw("<p>Oldest message</p>")


def thread():
    return [Email.from_bytes(r, uid) for uid, r in ((3, NEWEST), (2, MIDDLE), (1, OLDEST))]


def kinds(body, **options):
    return [(b.kind, body[b.start:b.end]) for b in split_body(body, **options)]


def test_split_body():
    body = "Yes.\n\nOn Mon, Al wrote:\n> a\n>\n> b\n\nBye\n-- \nMe\n555"
    assert kinds(body) == [
        ("text", "Yes.\n"), ("quote", "On Mon, Al wrote:\n> a\n>\n> b"), ("text", "\nBye"),
        ("signature", "-- \nMe\n555"),
    ]
    assert kinds("> short\nanswer") == [("text", "> short\nanswer")]
    assert [k for k, _ in kinds("> only\n> a\n> quote")] == ["text"]
    old = "Sure\n\nFrom: Al\nSent: Monday\nTo: Me\nSubject: Hi\n\ntext"
    assert [k for k, _ in kinds(old)] == ["text", "quote"]
    assert [k for k, _ in kinds(old, forwarded=True)] == ["text"]


def test_folding_and_numbers():
    page = Reading(thread())
    text = page.render().plain
    assert "▸ signature" in text and "3 quoted lines" not in text and "Where are" not in text
    assert "▸ Sam Lee" in text and text.count("From: ") == 1
    assert "1 tracker blocked" in text and "3 min read" in text and " 493201 " in text
    assert "hat[2]" in text and "www.paypal.com[3 → evil.example.net]" in text
    assert [line for line in text.split("\n") if "$" in line] == [
        "Mon      Harbour[1]    $12.00", "Tuesday  Old town       $8.50",
    ]
    everything = page.render(everything=True).plain
    assert "we going?" in everything and everything.count("From: ") == 3
    assert [everything[s:s + 5] for s in page.starts] == ["Re: P", "From:", "From:"]


def test_long_addresses_are_shortened_on_screen_only():
    url = "https://example.com/" + "a" * 200
    email = Email(body=f"see {url}, ok", links=[("", url)])
    text = render_thread([email], 2).plain
    assert "a…[1], ok" in text and url not in text and "2 older messages" in text


def test_every_character_survives_when_unfolded():
    body = "a https://x.test/1 b\n> q\n> r\n> s\n\nend https://x.test/2."
    email = Email(body=body, links=[("", "https://x.test/1"), ("", "https://x.test/2")])
    shown = Reading([email]).render(everything=True).plain
    assert body in shown.replace("[1]", "").replace("[2]", "")


def test_markdown_and_eml():
    email = thread()[0]
    item = export.to_markdown(email)
    text = item.data.decode()
    assert item.filename == "Re: Plans.md"
    assert "## Trip plan" in text and "**493201**" in text and "- Bring *shoes*" in text
    assert "[hat](<https://shop.example.com/hat?utm_source=mail&id=4&fbclid=zz>)" in text
    assert "```\nDay " in text and "- Harbour: <https://maps.example.com/a>" in text
    assert export.to_eml(email).data == NEWEST
    with pytest.raises(OSError):
        export.to_eml(Email())
    assert "\\*not bold\\*" in export.to_markdown(Email(body="*not bold*")).data.decode()
    assert len(export.file_name(Email(subject="\U0001f600" * 300), ".eml").encode()) < 240


class Client:
    def __init__(self, account, secret=None):
        self.account = account
        self.emails = thread()

    def folder(self, role):
        return Folder("INBOX", "Inbox", "inbox")

    def list_messages(self, *args):
        return [
            Summary(i, "Sam <sam@example.com>", "me@example.com", "Plans", datetime(2026, 1, i), "t")
            for i in (1, 2, 3)
        ], False

    def read_thread(self, *args):
        return self.emails, 0

    def move(self, *args):
        pass

    def set_flag(self, *args):
        pass


class App(GmailApp):
    def make_client(self, account, secret=None):
        return Client(account, secret)


async def settle(pilot):
    for _ in range(5):
        await pilot.pause(0.03)


def shown(app):
    return str(app.screen.query_one("#message", Static).content)


@pytest.fixture
async def opened(tmp_path):
    accounts.save_active(Account("me@gmail.com", "gmail"))
    app = App()
    app.cfg["downloads"] = str(tmp_path / "downloads")
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("enter")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        yield pilot


async def press(pilot, *keys):
    await pilot.press(*keys)
    await settle(pilot)


async def test_quotes_and_messages(opened):
    app = opened.app
    assert "Where are" not in shown(app)
    await press(opened, "o")
    assert "Where are" in shown(app)
    await press(opened, "o", "n")
    assert "Middle message about ferries\n" in shown(app) and app.screen._current() == 1
    await press(opened, "n", "n")
    assert app.screen._current() == 2
    await press(opened, "N", "N")
    assert app.screen._current() == 0 and app.screen.reader.scroll_offset.y == 0


async def test_click_unfolds(opened):
    app = opened.app
    await press(opened, "end")
    message = app.screen.query_one("#message", Static)
    line = app.screen._line_of(app.screen.page.starts[2])
    await opened.click("#reader", offset=(5, line - app.screen.reader.scroll_offset.y + 1 + message.styles.margin.top))
    await settle(opened)
    assert 2 in app.screen.page.unfolded


async def test_copy_code(opened):
    await press(opened, "y")
    assert opened.app.clipboard == "493201"


async def test_xray(opened):
    await press(opened, "X")
    assert isinstance(opened.app.screen, XrayScreen)
    text = str(opened.app.screen.query_one("#xray-text", Static).content)
    assert "A link doesn't go where it says" in text and "1 tracker blocked" in text
    await press(opened, "escape")
    assert opened.app.screen.page


async def test_link_by_number(opened, monkeypatch):
    urls = []
    monkeypatch.setattr("webbrowser.open", urls.append)
    app = opened.app
    await press(opened, "2")
    assert isinstance(app.screen, LinkScreen)
    detail = str(app.screen.query_one("#link-detail", Static).content)
    assert detail.startswith("shop.example.com") and "?id=4\n" in detail and "utm_source, fbclid" in detail
    assert not urls
    await press(opened, "9")
    assert "There are 3 links" in str(app.screen.query_one("#link-detail", Static).content)
    await press(opened, "enter")
    assert not urls
    await press(opened, "backspace", "enter")
    assert urls == ["https://shop.example.com/hat?id=4"] and app.screen.page
    await press(opened, "l")
    await press(opened, "j", "j", "enter")
    assert "names a different site" in str(app.screen.query_one("#link-detail", Static).content)


async def test_find(opened):
    app = opened.app
    await press(opened, "ctrl+g", *"ferries")
    find = app.screen.query_one("#find", Input)
    assert find.border_title == "1 of 1"
    line = app.screen._line_of(app.screen.page.plain.index("ferries"))
    top = app.screen.reader.scroll_offset.y
    assert top <= line < top + 38
    find.value = "MESSAGE"
    await settle(opened)
    await press(opened, "enter")
    assert find.border_title == "2 of 2"
    await press(opened, "enter")
    assert find.border_title == "1 of 2"
    await press(opened, "escape")
    assert not find.display and app.screen.focused is app.screen.reader
    await press(opened, "escape")
    assert app.screen.focused is app.screen.options


async def test_focus_mode(opened):
    screen = opened.app.screen
    await press(opened, "F")
    assert not screen.query_one("#list-panel").display
    assert screen.query_one("#message").size.width <= 76
    await press(opened, "escape")
    assert screen.query_one("#list-panel").display and screen.focused is screen.reader
    await press(opened, "F", "e")
    assert screen.query_one("#list-panel").display


async def test_save(opened, tmp_path):
    await press(opened, "S")
    await press(opened, "enter")
    await press(opened, "S")
    await press(opened, "j", "enter")
    names = sorted(p.name for p in (tmp_path / "downloads").iterdir())
    assert names == ["Re_ Plans.eml", "Re_ Plans.md"]
    assert (tmp_path / "downloads" / names[0]).read_bytes() == NEWEST


async def test_keys_without_a_message():
    accounts.save_active(Account("me@gmail.com", "gmail"))
    app = App()
    async with app.run_test(size=(120, 40)) as pilot:
        await press(pilot, "enter")
        await press(pilot, "X", "y", "o", "n", "N", "F", "S", "ctrl+g", "1", "0", "l")
        assert app.screen.query_one("#list-panel").display and not app.screen.page
