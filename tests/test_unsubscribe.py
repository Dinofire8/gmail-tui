import http.server
import socket
import threading

import pytest

from gmail_tui import unsubscribe
from gmail_tui.insights import DAY, Record
from gmail_tui.unsubscribe import Method, UnsubscribeError, methods

ME = "me@example.com"
POST = "List-Unsubscribe=One-Click"
LINK = "<https://news.example.com/u?id=1>"


def test_prefers_one_click_then_email_then_link():
    header = f"<mailto:u@example.com?subject=stop%20it&body=a+b>, <http://example.com/x>, {LINK}"
    assert [m.kind for m in methods(header, POST)] == ["one-click", "email", "link"]
    assert [m.kind for m in methods(header)] == ["email", "link"]
    mail, link = methods(header)
    assert (mail.target, mail.host, mail.subject, mail.body) == ("u@example.com", "example.com", "stop it", "a+b")
    assert link.host == "news.example.com"  # the encrypted one


def test_one_click_needs_https():
    assert [m.kind for m in methods("<http://example.com/x>", POST)] == ["link"]


@pytest.mark.parametrize("url", [
    "http://localhost/x", "https://127.0.0.1/x", "https://127.1/x", "https://0x7f.1/x", "https://10.0.0.1/",
    "https://[::1]/", "https://[::ffff:192.168.0.1]/", "https://router/x", "https://nas.local/",
    "https://user:pw@example.com/", "https://2130706433/", "file:///etc/passwd", "javascript:alert(1)",
    "https:///x", "https://example.com:abc/", "http://169.254.169.254/",
])
def test_unsafe_links_are_ignored(url):
    assert methods(f"<{url}>", POST) == []


@pytest.mark.parametrize("uri", [
    "mailto:", "mailto:a@example.com,b@example.com", "mailto:a%0Ab@example.com", "mailto:nobody", "mailto:a@localhost",
])
def test_bad_addresses_are_ignored(uri):
    assert methods(f"<{uri}>") == []


def test_mailto_cannot_add_recipients_or_headers():
    [method] = methods("<mailto:u@example.com?cc=x@example.com&subject=a%0D%0ABcc:%20y@example.com>")
    assert "\n" not in method.subject and method.target == "u@example.com"
    assert "x@example.com" not in method.body + method.subject


def test_folded_and_foreign_hosts():
    assert methods("<https://example.com/a\r\n b>")[0].target == "https://example.com/ab"
    assert methods("<https://ex\u0430mple.com/>")[0].host.startswith("xn--")
    assert methods("no brackets") == [] == methods("")


def test_related():
    assert unsubscribe.related("news.example.com", "a@example.com")
    assert unsubscribe.related("example.com", "a@mail.example.com")
    assert not unsubscribe.related("example.org", "a@example.com")
    assert not unsubscribe.related("evil-example.com", "a@example.com")
    assert not unsubscribe.related("other.co.uk", "a@shop.co.uk")


@pytest.mark.parametrize("address,public", [
    ("93.184.216.34", True), ("10.1.2.3", False), ("127.0.0.1", False), ("0.0.0.0", False),
    ("100.64.0.1", False), ("224.0.0.1", False), ("::1", False), ("fe80::1%eth0", False),
    ("fd00::1", False), ("::ffff:10.0.0.1", False), ("64:ff9b::a00:1", False),
    ("64:ff9b::5db8:d822", True), ("2002:7f00:1::", False), ("2606:2800:220:1::1", True),
])
def test_public_addresses(address, public):
    assert unsubscribe._public(address) == public


def resolves_to(monkeypatch, *addresses):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (x, 443)) for x in addresses])


def test_private_lookup_is_refused(monkeypatch):
    # One bad answer among good ones is enough.
    resolves_to(monkeypatch, "93.184.216.34", "192.168.1.1")
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(UnsubscribeError, match="private"):
        unsubscribe.one_click(methods(LINK, POST)[0])


def test_connects_to_the_checked_address(monkeypatch):
    resolves_to(monkeypatch, "2606:2800:220:1::1", "93.184.216.34")
    used = []

    def connect(address, timeout):
        used.append((address, timeout))
        raise ConnectionRefusedError("no")

    monkeypatch.setattr(socket, "create_connection", connect)
    with pytest.raises(UnsubscribeError, match="didn't answer"):
        unsubscribe.one_click(methods(LINK, POST)[0])
    assert used == [(("93.184.216.34", 443), unsubscribe.TIMEOUT)]


@pytest.fixture
def server(monkeypatch):
    """A local server standing in for the sender's, reached without TLS."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        status = 200

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            requests.append((self.command, self.path, dict(self.headers), body))
            self.send_response(self.status)
            self.send_header("Location", "https://example.org/other")
            self.send_header("Set-Cookie", "a=b")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()

    def connect(self):
        self.sock = socket.create_connection(httpd.server_address, 5)

    monkeypatch.setattr(unsubscribe._PinnedConnection, "connect", connect)
    monkeypatch.setattr(unsubscribe, "_resolve", lambda host, port: "127.0.0.1")
    httpd.requests, httpd.handler = requests, Handler
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def test_one_click_request(server):
    unsubscribe.one_click(methods(LINK, POST)[0])
    [(command, path, headers, body)] = server.requests
    assert (command, path, body) == ("POST", "/u?id=1", POST)
    assert headers["Host"] == "news.example.com" and "Cookie" not in headers
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"


@pytest.mark.parametrize("status,message", [(302, "redirect"), (307, "redirect"), (404, "404"), (500, "500")])
def test_one_click_failures(server, status, message):
    server.handler.status = status
    with pytest.raises(UnsubscribeError, match=message):
        unsubscribe.one_click(methods(LINK, POST)[0])
    assert len(server.requests) == 1  # nothing was followed


def test_history_flags_late_mail():
    unsubscribe.remember(ME, "News@example.com", Method("link", "https://example.com", "example.com"))
    history = unsubscribe.load_history(ME)
    at = history["news@example.com"]["at"]

    def mail(days, sender="news@example.com"):
        return Record("INBOX", 1, at + days * DAY, False, sender, "", [], "", "t")

    assert unsubscribe.late_mail([mail(3), mail(9)], history) == {}
    assert unsubscribe.late_mail([mail(3), mail(11), mail(20), mail(20, "x@example.com")], history) == {
        "news@example.com": 2}
