import random
import time
import unicodedata

import pytest

from gmail_tui import links as web
from gmail_tui.htmltext import read_html
from gmail_tui.models import Email, clean


def marked(page, style):
    return [page.text[m.start:m.end] for m in page.marks if m.style == style]


def test_structure():
    page = read_html(
        "<h1>Big  <i>news</i></h1><p>Some <b>bold</b> text</p><ol start=3><li><p>c</p><li>d<ul><li>in</ul></ol>"
        "<pre>if x:\n    go()</pre>"
    )
    assert page.text == "Big news\n\nSome bold text\n\n3. c\n4. d\n  • in\n\nif x:\n    go()"
    assert marked(page, "h1") == ["Big news"] and marked(page, "bold") == ["bold"]
    assert marked(page, "italic") == ["news"]


def test_table_lines_up():
    page = read_html(
        "<table><tr><th>Item<th>Price<tr><td>Lamp<td>$5.00<tr><td>Longer lamp<td>$150.00</table>"
    )
    assert page.text.split("\n") == [
        "Item           Price", "───────────  ───────", "Lamp           $5.00", "Longer lamp  $150.00",
    ]


def test_wide_table_becomes_a_list():
    long = "word " * 12
    page = read_html(f"<table><tr><th>A<th>B<tr><td>{long}<td>{long}<tr><td>x<td>y</table>")
    assert page.text.endswith("A: x\nB: y")


def test_layout_table_and_quotes():
    page = read_html(
        "<table><tr><td><table><tr><td><p>Hello</p><p>there</p></table></table>"
        "<blockquote>one<p>two</p><blockquote>deep</blockquote></blockquote>after"
    )
    assert page.text == "Hello\n\nthere\n\n> one\n>\n> two\n>\n> > deep\n\nafter"


def test_marks_survive_nesting():
    page = read_html(
        "<blockquote><table><tr><td>a<td><a href='https://x.test/1'>one <b>two</b></a>"
        "<tr><td>b<td>c</table></blockquote>"
    )
    assert marked(page, "link") == ["one two"] and marked(page, "bold") == ["two"]


def test_hidden_text_is_skipped_but_never_eats_the_message():
    assert read_html("<div style='display: none'>x<div>y</div></div>z").text == "z"
    assert read_html("<div style='display:none'>x<p>the whole message").text == "x\n\nthe whole message"


def test_pixels():
    page = read_html(
        "<img src='https://a.test/o.gif' width=1 height=1><img src='https://b.test/x' style='width:1px;height:1px'>"
        "<img src='https://c.test/wf/open?u=1' alt=''><img src='https://d.test/photo.jpg' width=100 alt='A cat'>"
        "<img src='cid:logo' width=1 height=1><div style='display:none'><img src='https://e.test/p'></div>"
    )
    assert [web.host(p) for p in page.pixels] == ["a.test", "b.test", "c.test", "e.test"]
    assert page.text == "A cat"


def test_terminal_safe_whatever_comes_in():
    random.seed(4)
    bits = [
        "<table>", "</table>", "<tr>", "<td>", "<th>", "<ul>", "<li>", "</ul>", "<a href='https://x.test/\x1b]8;;'>",
        "</a>", "<b>", "</b>", "<pre>", "</pre>", "\x1b[31m", "&#27;[2J", "&#x9b;", "\u202e", "text", " ", "\n", "<br>",
        "<blockquote>", "</blockquote>", "<img alt='\x07&#7;' src=x>", "<hr>", "é", "<p>", "&zwnj;", "<h2>", "</h2>",
        "<div hidden>", "</div>", "<td colspan=3>",
    ]
    for _ in range(400):
        page = read_html("".join(random.choices(bits, k=40)))
        assert clean(page.text, multiline=True) == page.text
        everything = page.text + "".join(a + b for a, b in page.links) + "".join(m.url for m in page.marks)
        assert not any(unicodedata.category(c) == "Cc" and c != "\n" for c in everything)
        assert all(0 <= m.start < m.end <= len(page.text) for m in page.marks)


def test_hostile_nesting_is_quick():
    start = time.monotonic()
    read_html("<table><tr><td>x" * 3000)
    read_html("<b><a href=https://x.test>x" * 3000)
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("url,expected", [
    ("https://x.test/a?utm_source=n&id=5&fbclid=z#top", "https://x.test/a?id=5#top"),
    ("https://x.test/a?utm_source=n", "https://x.test/a"),
    ("https://x.test/a?b=%20c+d&&e", "https://x.test/a?b=%20c+d&&e"),
    ("https://x.test/login?token=abc&UTM_medium=email", "https://x.test/login?token=abc"),
    ("https://x.test/v?utm_source=n&signature=abc", "https://x.test/v?utm_source=n&signature=abc"),
    ("https://x.test/v?gclid=n&X-Amz-Signature=abc", "https://x.test/v?gclid=n&X-Amz-Signature=abc"),
    ("https://x.test/#/r?utm_source=n", "https://x.test/#/r?utm_source=n"),
])
def test_strip_tracking(url, expected):
    assert web.strip_tracking(url)[0] == expected


def test_hosts():
    assert web.host("https://evil.test\\@paypal.com/") == "evil.test"
    assert web.host("http://[bad") == ""
    assert web.tidy(" https://x\n.test/a b\x1b") == "https://x.test/a%20b"
    assert web.org_domain("a.b.example.co.uk") == "example.co.uk"
    assert web.org_domain("me.github.io") == "me.github.io"


def multipart(kind, *parts):
    body = "".join(f"--b\r\nContent-Type: {t}\r\n\r\n{text}\r\n" for t, text in parts)
    return Email.from_bytes(f"Content-Type: multipart/{kind}; boundary=b\r\n\r\n{body}--b--\r\n".encode())


def test_html_is_preferred_only_where_there_is_a_choice():
    rich = multipart("alternative", ("text/plain", "plain"), ("text/html", "<b>rich</b>"))
    assert rich.body == "rich" and rich.marks
    stub = multipart("alternative", ("text/plain", "real message " * 40), ("text/html", "<p>view online</p>"))
    assert stub.body.startswith("real message")
    both = multipart("mixed", ("text/plain", "first"), ("text/html", "<b>second</b>"))
    assert both.body == "first\n\nsecond" and both.body[both.marks[0].start:] == "second"
