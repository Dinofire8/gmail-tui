import json
import stat

import keyring
import pytest
from keyring.backends.fail import Keyring as NoKeyring

from gmail_tui import accounts, auth, compose, config
from gmail_tui.accounts import Account, detect_provider
from gmail_tui.client import MailClient, decode_folder, parse_fetch, parse_folder, quote
from gmail_tui.models import Attachment, Email, html_to_text
from gmail_tui.tui.screens.inbox import save_attachment

ME = Account("me@gmail.com", "gmail", name="Me, Myself")


@pytest.mark.parametrize("email,provider", [
    ("a@gmail.com", "gmail"), ("a@Yahoo.co.uk", "yahoo"), ("a@ymail.com", "yahoo"),
    ("a@example.com", None), ("a@notgmail.com", None), ("", None),
])
def test_detect_provider(email, provider):
    assert detect_provider(email) == provider


def test_config_merges_without_changing_defaults():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text(json.dumps(
        {"theme": {"primary": "#ffffff"}, "inbox": {"max_results": "x"}, "unknown": {"a": 1}}
    ))
    loaded, warning = config.load_config()
    assert loaded["theme"]["primary"] == "#ffffff"
    assert loaded["theme"]["text"] == "#e0e0e0"
    assert loaded["inbox"]["max_results"] == 50
    assert "inbox.max_results" in warning
    assert config.DEFAULT_CONFIG["theme"]["primary"] == "#9b59b6"


def test_broken_config_falls_back():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text("{nope")
    loaded, warning = config.load_config()
    assert loaded == config.DEFAULT_CONFIG and warning


def test_accounts_active_first():
    accounts.save_active(ME)
    other = Account("o@yahoo.com", "yahoo")
    accounts.save_active(other)
    assert accounts.load_accounts() == [other, ME]
    accounts.remove_account(other.email)
    assert accounts.load_accounts() == [ME]


def test_secret_goes_to_keyring():
    assert auth.save_secret(ME.email, "s3cret")
    assert auth.load_secret(ME.email) == "s3cret"
    assert not list(config.CONFIG_DIR.glob("*"))
    auth.delete_secret(ME.email)
    assert auth.load_secret(ME.email) is None


def test_secret_file_is_private_without_keyring():
    keyring.set_keyring(NoKeyring())
    assert not auth.save_secret(ME.email, "s3cret")
    path = config.CONFIG_DIR / "secrets.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert auth.load_secret(ME.email) == "s3cret"
    auth.delete_secret(ME.email)
    assert not path.exists()


def test_html_to_text():
    text, links = html_to_text(
        "<head><style>p{}</style></head><body><p>Hi&nbsp;<b>there</b></p>"
        "<a href='https://x.test/a'>Click <i>me</i></a><a href='javascript:alert(1)'>no</a>"
        "<ul><li>one<li>two</ul><script>bad()</script></body>"
    )
    assert "Hi there" in text and "• one\n" in text
    assert "bad()" not in text and "p{}" not in text
    assert links == [("Click me", "https://x.test/a")]


def test_unclosed_head_keeps_body():
    assert html_to_text("<head><title>x</title><body>hello")[0] == "hello"


def test_html_only_message_and_escape_codes():
    email = Email.from_bytes(
        b"From: a@b.c\r\nSubject: =?utf-8?b?w6k=?= \x1b[31m\r\nContent-Type: text/html\r\n\r\n"
        b"<p>one\x1b]0;pwned\x07</p>"
    )
    assert email.body.startswith("one")
    assert "\x1b" not in email.body + email.subject and "\x07" not in email.body


def test_unknown_charset():
    email = Email.from_bytes(b"Content-Type: text/plain; charset=nonsense\r\n\r\nstill here")
    assert email.body == "still here"


@pytest.mark.parametrize("line,name,label,role", [
    (b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"', "[Gmail]/Sent Mail", "Sent Mail", "sent"),
    (b'(\\HasNoChildren) "/" "INBOX"', "INBOX", "Inbox", "inbox"),
    (b'(\\HasNoChildren) "/" Bulk', "Bulk", "Bulk", "spam"),
    (b'() "/" "R&AOk-sum&AOk-s"', "R&AOk-sum&AOk-s", "Résumés", ""),
    (b'() "/" "a \\"b\\""', 'a "b"', 'a "b"', ""),
])
def test_parse_folder(line, name, label, role):
    folder = parse_folder(line)
    assert (folder.name, folder.label, folder.role) == (name, label, role)


def test_folder_helpers():
    assert parse_folder(b'(\\HasChildren \\Noselect) "/" "[Gmail]"') is None
    assert decode_folder("A &- B") == "A & B"
    assert quote('a"\r\nb') == '"a\\"  b"'


def test_fetch_attributes_after_literal():
    rows = parse_fetch([(b"1 (UID 7 BODY[] {2}", b"hi"), b" FLAGS (\\Seen))", (b"2 (UID 8", b"x"), b")"])
    assert [r[1] for r in rows] == [b"hi", b"x"]
    assert b"\\Seen" in rows[0][0]


class GmailConn:
    """Records commands, answering like Gmail."""

    capabilities = ("X-GM-EXT-1", "MOVE")
    literal = None

    def __init__(self):
        self.commands = []

    def select(self, folder):
        return "OK", [b"3"]

    def response(self, code):
        return code, [b"1"]

    def list(self):
        return "OK", [b'(\\All) "/" "[Gmail]/All Mail"', b'(\\Trash) "/" "[Gmail]/Trash"']

    def uid(self, *args):
        self.commands.append((*args, self.literal))
        self.literal = None
        return "OK", [b"4 9"]


@pytest.fixture
def gmail():
    client = MailClient(ME, "x")
    client._conn, client._gmail = GmailConn(), True
    return client


def test_gmail_archive_covers_whole_conversation(gmail):
    gmail.move("INBOX", [9], "123", "archive")
    assert gmail._conn.commands == [
        ("SEARCH", "X-GM-THRID", "123", None),
        ("MOVE", "9,4", '"[Gmail]/All Mail"', None),
    ]


def test_gmail_search(gmail):
    assert gmail._search(gmail._conn, 'from:"bo"') == [4, 9]
    gmail._search(gmail._conn, "é")
    assert gmail._conn.commands == [
        ("SEARCH", "X-GM-RAW", '"from:\\"bo\\""', None),
        ("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW", "é".encode()),
    ]


MAIL = Email(
    subject="Hi", sender="Bo B. <bo@x.com>", to="me@gmail.com, Al <al@x.com>", cc="cy@x.com, bo@x.com",
    date="Mon", message_id="<2@x>", references="<1@x>", body="line",
)


def test_reply_all_excludes_me_and_duplicates():
    draft = compose.reply(MAIL, "me@gmail.com", everyone=True)
    assert draft.to == '"Bo B." <bo@x.com>'
    assert draft.cc == "Al <al@x.com>, cy@x.com"
    assert draft.subject == "Re: Hi" and "> line" in draft.body
    message = compose.build_message(ME, draft)
    assert message["References"] == "<1@x> <2@x>"
    assert message["From"] == '"Me, Myself" <me@gmail.com>'


def test_reply_to_own_message_goes_to_recipient():
    mine = Email(sender="Me <ME@gmail.com>", to="bo@x.com")
    assert compose.reply(mine, "me@gmail.com").to == "bo@x.com"


@pytest.mark.parametrize("to", ["", "nobody", "a@b.c, oops"])
def test_bad_recipients(to):
    with pytest.raises(ValueError):
        compose.build_message(ME, compose.Draft(to=to))


def test_forward_keeps_attachments():
    draft = compose.forward(Email(subject="x", attachments=[Attachment("a.bin", "x/y", b"\0\1")]))
    draft.to = "a@b.c"
    again = Email.from_bytes(compose.build_message(ME, draft).as_bytes())
    assert again.attachments == [Attachment("a.bin", "x/y", b"\0\1")]


def test_save_attachment_is_contained_and_never_overwrites(tmp_path):
    item = Attachment("../../.bashrc", "text/plain", b"x")
    first, second = save_attachment(item, tmp_path), save_attachment(item, tmp_path)
    assert first.parent == second.parent == tmp_path
    assert first != second and not first.name.startswith(".")


def test_save_config_round_trip_keeps_unknown_keys():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text('{"mine": 1, "inbox": {"extra": 2}}')
    cfg, _ = config.load_config()
    cfg["inbox"]["mark_read_on_open"] = False
    config.save_config(cfg)
    assert config.load_config() == (cfg, None)
    raw = json.loads(config.CONFIG_PATH.read_text())
    assert raw["mine"] == 1 and raw["inbox"]["extra"] == 2


def test_save_config_backs_up_a_broken_file():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text("{nope")
    config.save_config(config.DEFAULT_CONFIG)
    assert config.CONFIG_PATH.with_suffix(".json.bak").read_text() == "{nope"


def test_bad_color_is_ignored_and_old_config_keeps_its_colors():
    config.CONFIG_DIR.mkdir()
    config.CONFIG_PATH.write_text('{"theme": {"primary": "purpel", "text": "#ffffff"}}')
    cfg, warning = config.load_config()
    assert cfg["theme"]["primary"] == "#9b59b6" and "theme.primary" in warning
    assert cfg["color_scheme"] == config.CUSTOM


def test_signature_goes_above_the_quote():
    draft = compose.with_signature(compose.reply(MAIL, "me@gmail.com"), "Me\n")
    assert draft.body.startswith("\n\n-- \nMe\n") and draft.body.index("Me") < draft.body.index("> line")
    assert compose.with_signature(MAIL, " ") is MAIL
