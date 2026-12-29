import pytest

from gmail_tui.codes import bare, find_code
from gmail_tui.models import Email


@pytest.mark.parametrize("subject,body,code", [
    ("Your verification code", "Your verification code is 493201. It expires in 10 minutes.", "493201"),
    ("482913 is your Example code", "Hi", "482913"),
    ("Sign in", "Enter this verification code:\n\n739 204\n\nCall 555-0100 for help.", "739 204"),
    ("Code", "Here's your one-time password:\n8 1 2 3 4 5\n", "812345"),
    ("G-552201 is your Google verification code", "", "G-552201"),
    ("Hello", "Your login code: 2024", "2024"),
    ("Security code", "Use the security code below to sign in.\nK7PQ-2M4X", "K7PQ-2M4X"),
    ("Hi", "Your code is 77120", "77120"),
    ("Security alert", "Use 550123 as your security code.", "550123"),
])
def test_found(subject, body, code):
    assert find_code(Email(subject=subject, body=body)) == code


@pytest.mark.parametrize("subject,body", [
    ("Order 48291033 shipped", "Your order number is 48291033. Tracking code: 992811002."),
    ("Save", "Use code SAVE20 at checkout"),
    ("Save", "Use code SPRING25 for 25% off"),
    ("Save", "Use code WINTER26 before Sunday"),
    ("Call us", "To get your verification code call 555-010-2030 or (555) 010-2030"),
    ("Security", "We changed how security codes work in 2026. See 10 tips."),
    ("Your verification code was used", "On 12/03/2026 at 10:45 from 192.0.2.44. Case 882710."),
    ("Your trip", "Confirmation code: 58201934. Your flight leaves at 9."),
    ("Invite", "Join Zoom Meeting\nMeeting ID: 812 3344 5566\nPasscode: 482913"),
    ("Invoice", "Amount due $4820. Your account code is on file, invoice 448201."),
    ("Re: hi", "> Your verification code is 493201"),
    ("Address", "Our zip code is 90210"),
    ("", ""),
])
def test_not_found(subject, body):
    assert find_code(Email(subject=subject, body=body)) is None


def test_bare():
    assert [bare(c) for c in ("739 204", "123-456", "G-552201", "K7PQ-2M4X")] == [
        "739204", "123456", "552201", "K7PQ-2M4X"]
