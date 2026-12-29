import pytest

from gmail_tui import safety
from gmail_tui.models import Attachment, Email
from gmail_tui.safety import NOTHING, imitates, mismatch, owner, read_checks, xray

GOOD = (
    "mx.google.com; dkim=pass header.i=@example.com header.s=s1 header.b=\"aB/c+d\"; "
    "spf=pass (google.com: domain of bounce@example.com designates 192.0.2.1 as permitted sender) "
    "smtp.mailfrom=bounce@example.com; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=example.com"
)


def titles(email):
    return [f.title for f in xray(email).notable]


def mail(sender="Shop <news@example.com>", auth=GOOD, **fields):
    return Email(sender=sender, auth_results=auth, **fields)


def test_checks_come_only_from_the_provider():
    assert read_checks(GOOD).confirmed and read_checks(GOOD, "gmail").confirmed
    assert not read_checks(GOOD, "yahoo").results
    assert not read_checks("mx.evil.test; dmarc=pass").results
    assert not read_checks("notgoogle.com; dmarc=pass").results
    assert read_checks("atlas1.mail.yahoo.com; dkim=unknown; dmarc=pass(p=REJECT) header.from=x.com", "yahoo").confirmed
    # a sender can choose the text in comments and in the return address
    assert read_checks("mx.google.com; spf=pass (a; dmarc=pass) smtp.mailfrom=x").results == {"spf": "pass"}
    assert not read_checks('mx.google.com; spf=pass smtp.mailfrom="a; dmarc=pass; b"@evil.test').confirmed


def test_only_the_topmost_result_is_read():
    raw = (
        "Authentication-Results: mx.google.com; dmarc=fail header.from=example.com\r\n"
        "Received: from x\r\nAuthentication-Results: mx.google.com; dmarc=pass\r\n"
        "From: Boss <boss@example.com>\r\n\r\nhello"
    )
    email = Email.from_bytes(raw.encode())
    assert "dmarc=fail" in email.auth_results
    assert titles(email) == ["The sender's address may be forged"]


def test_verdict_never_promises_safety():
    report = xray(mail(body="Hi, lunch on Friday?"))
    assert report.verdict == NOTHING and not report.notable
    assert "safe" not in " ".join(f.title + f.detail for f in report.findings).lower()


@pytest.mark.parametrize("sender,flagged", [
    ('"service@paypal.com" <x@example.net>', True),
    ("PayPal <x@example.net>", True),
    ("PayPal Security Team <x@example.net>", True),
    ("Bank of America Alerts <x@example.net>", True),
    ("P\u0430yPal <x@example.net>", True),  # Cyrillic a
    ("PayPal <service@paypal.com>", False),
    ("PayPal <service@intl.paypal.com>", False),
    ("Amazon <a@amazon.co.uk>", False),
    ("Google Calendar <c@google.com>", False),
    ("Apple Insider <news@example.net>", False),
    ("Chase <chase@example.net>", False),
    ("Chase Alerts <chase@example.net>", True),
    ("'sam@example.org' via Group <group@example.net>", False),
    ("Иван Петров <ivan@example.net>", False),
])
def test_names(sender, flagged):
    assert bool(titles(mail(sender))) == flagged


@pytest.mark.parametrize("domain,brand", [
    ("paypa1.com", "paypal"), ("arnazon.com", "amazon"), ("paypall.com", "paypal"),
    ("micros0ft.com", "microsoft"), ("paypal-secure.com", "paypal"), ("payapl.com", "paypal"),
    ("paypal.com.example.net", "paypal"), ("xn--pypal-4ve.com", "paypal"),
    ("paypal.com", ""), ("mail.paypal.com", ""), ("shopify.com", ""), ("stripes.com", ""),
    ("applebees.com", ""), ("pineapple.com", ""), ("paypay.ne.jp", ""), ("amazon.de", ""),
])
def test_imitations(domain, brand):
    assert imitates(domain) == brand


def test_ordinary_foreign_domain_is_only_mentioned():
    report = xray(mail(links=[("hier", "https://xn--mnchen-3ya.de/")]))
    assert not report.notable and "münchen.de (xn--mnchen-3ya.de)" in report.findings[0].detail


@pytest.mark.parametrize("label,url,named", [
    ("https://example.org/login", "https://evil.test/x", "example.org"),
    ("www.example.org", "https://evil.test/x", "www.example.org"),
    ("Sign in at https://example.org", "https://evil.test/x", "example.org"),
    ("example.org", "https://shop.example.org/x", ""),
    ("Click here", "https://evil.test/x", ""),
    ("notes.md", "https://evil.test/x", ""),
    ("me@example.org", "https://evil.test/x", ""),
    ("example.org", "https://nam01.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.org%2Fa&data=1", ""),
    ("youtube.com", "https://youtu.be/abc", ""),
])
def test_mismatch(label, url, named):
    assert mismatch(label, url) == named


def test_link_tricks():
    assert titles(mail(links=[("Pay", "https://example.com@evil.test/")])) == ["A link hides its real site"]
    assert titles(mail(links=[("Pay", "http://203.0.113.9/a")])) == ["A link goes to a bare number"]
    assert not titles(mail(links=[("Router", "http://192.168.1.1/")]))
    assert titles(mail(links=[("example.org", "https://evil.test/")])) == ["A link doesn't go where it says"]


@pytest.mark.parametrize("name,flagged", [
    ("invoice.pdf.exe", True), ("setup.msi", True), ("budget.xlsm", True), ("login.html", True),
    ("report.pdf", False), ("photo.jpeg", False), ("logo.svg", False), ("photos.zip", False),
    ("v1.2 notes.docx", False), ("README", False),
])
def test_attachments(name, flagged):
    assert bool(titles(mail(attachments=[Attachment(name, "x/y", b"")]))) == flagged


def test_wording():
    threat = "Your account will be suspended. Verify your account within 24 hours."
    assert titles(mail(body=threat)) == ["It rushes you to pay or confirm something"]
    assert titles(mail("Al <al@example.com>", body="Buy some gift cards, scratch them and send me the codes"))
    assert not titles(mail("Netflix <info@netflix.com>", body=threat))
    assert not titles(mail(body="Act now! 20% off everything ends tonight."))
    assert not titles(mail(body="Can you send the report as soon as possible?"))
    assert not titles(mail(body=f"Is this real?\n> {threat}"))


def test_reply_address_matters_only_with_something_else():
    plain = mail(reply_to="helper@example.net", body="Thanks for your order")
    assert not titles(plain)
    assert any("Replies go" in f.title for f in xray(plain).findings)
    plain.body = "Wire transfer needed, urgent."
    assert "Replies go to a different address" in titles(plain)


NEWSLETTER = b"""\
Authentication-Results: mx.google.com; dkim=pass header.i=@example.com; spf=pass smtp.mailfrom=b.example.com;
 dmarc=pass (p=NONE) header.from=example.com
From: Weekly Example <news@example.com>
Reply-To: hello@example.org
List-Unsubscribe: <https://click.example.com/u>
Subject: Last chance: save 40% before midnight
Content-Type: text/html; charset=utf-8

<div style="display:none">peek</div><h1>Deals</h1><p>Act now, urgent offers! Pay with gift cards or crypto.</p>
<a href="https://u1.ct.sendgrid.net/ls/click?upn=abc">www.example.com</a>
<a href="https://r.esp-mail.test/1/aaa">example.net/story</a><a href="https://r.esp-mail.test/1/bbb">Two</a>
<a href="https://r.esp-mail.test/1/ccc">apple.com</a><a href="https://r.esp-mail.test/1/ddd">Four</a>
<img src="https://u1.ct.sendgrid.net/wf/open?upn=x" width="1" height="1">
<p>You can change your password in settings. Unsubscribe any time.</p>
"""


def test_ordinary_newsletter_is_quiet():
    report = xray(Email.from_bytes(NEWSLETTER.replace(b"Pay with gift cards or crypto.", b"")))
    assert report.notable == [] and report.trackers == 1 and report.tracked_links == 1


def test_phish_in_newsletter_clothing_is_not():
    raw = NEWSLETTER.replace(b"example.com", b"evil.test").replace(b"www.evil.test", b"www.paypal.com")
    raw = raw.replace(b"You can", b"Your account will be suspended. Verify your account. You can")
    assert "A link doesn't go where it says" in titles(Email.from_bytes(raw))


def test_owner():
    assert owner("smile.amazon.co.jp") == "amazon" and owner("paypal.tk") == "" == owner("example.com")
    assert all(owner(d[0]) for d in safety.BRANDS.values())


def test_broken_input_is_survivable():
    email = mail("", links=[("x.com", "http://[bad"), ("", "https:///"), ("a", "https://xn--\u00ff.com")], reply_to="@@")
    xray(email)
