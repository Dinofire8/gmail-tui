import pytest
from textual.widgets import Button, Input, OptionList, Static, Switch
from test_offline import ME, Server, row

from gmail_tui import accounts, config, search, store as storage
from gmail_tui.accounts import Account
from gmail_tui.offline import CachedClient
from gmail_tui.tui.app import GmailApp
from gmail_tui.tui.offline import OfflineBar
from gmail_tui.tui.screens.home import HomeScreen
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.screens.search import ResultScreen, SearchScreen


class App(GmailApp):
    def __init__(self, server):
        super().__init__()
        self.server = server

    def make_client(self, account, secret=None):
        self.server.account = account
        return CachedClient(self.server, self._mail_store(account), self.cfg["offline"]["fetch_ahead"])


async def settle(pilot, times=6):
    for _ in range(times):
        await pilot.pause(0.03)


async def until(pilot, condition):
    for _ in range(100):
        if condition():
            return
        await pilot.pause(0.03)
    assert condition()


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(OfflineBar, "TICK", 0.05)
    monkeypatch.setattr(OfflineBar, "RETRY", 0.1)
    monkeypatch.setattr("gmail_tui.offline.RETRY", 0)


@pytest.fixture
def server():
    accounts.save_active(Account(ME, "gmail"))
    server = Server()
    server.rows["INBOX"][0].unread = server.rows["INBOX"][1].unread = False
    return server


def bar(app):
    return app.screen.query_one(OfflineBar)


async def test_starts_offline_from_saved_mail_and_recovers(server):
    client = CachedClient(server, storage.open_store(ME))
    client.folders()
    client.list_messages("INBOX", 50)
    client.read_thread("INBOX", [3], "<3@example.com>")
    server.down = True
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("1")
        await until(pilot, lambda: bar(app).display)
        assert "Offline, showing saved mail from" in str(bar(app).content)
        assert [t.latest.uid for t in app.screen.threads] == [3, 2, 1]
        await pilot.press("enter")
        await settle(pilot)
        assert "text 3" in str(app.screen.query_one("#message", Static).content)
        assert "flag" not in server.calls  # reading offline doesn't try to mark it read
        await pilot.press("escape", "d")
        await until(pilot, lambda: not app.pending and len(app.screen.threads) == 3)
        assert any("nothing was changed" in n.message for n in app._notifications)
        server.rows["INBOX"].append(row(4, unread=True))
        server.down = False
        await until(pilot, lambda: not bar(app).display and len(app.screen.threads) == 4)
        await pilot.press("d")
        await until(pilot, lambda: len(server.rows["INBOX"]) == 3)


async def test_saved_list_shows_before_the_server_answers(server):
    CachedClient(server, storage.open_store(ME)).list_messages("INBOX", 50)
    seen = []
    app = App(server)
    server.during = lambda: seen.append(len(getattr(app.screen, "threads", ())))
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("1")
        await until(pilot, lambda: "list" in server.calls[1:])
        assert seen[-1] == 3


async def test_fetches_unread_mail_ahead(server):
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("1")
        await until(pilot, lambda: app.client.store.has_thread("INBOX", [3], "<3@example.com>"))
        assert server.calls.count("read") == 1 and "flag" not in server.calls


async def test_search_opens_results(server):
    server.rows["INBOX"].append(row(9, "Ana [b] <ana@example.com>", "Lunch [/red] friday"))
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("1")
        await until(pilot, lambda: getattr(app.screen, "threads", None))
        await pilot.press("ctrl+f")
        await until(pilot, lambda: isinstance(app.screen, SearchScreen) and app.screen.entries)
        await pilot.press(*"lunch")
        await until(pilot, lambda: len(app.screen.entries) == 2)
        assert "1 match" in str(app.screen.query_one("#find-status", Static).content)
        await pilot.press("ctrl+s")
        await settle(pilot)
        assert search.load_searches(ME)[0] == ["lunch"]
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ResultScreen) and app.screen.emails)
        assert app.screen.emails[0].uid == 9 and app.screen.folder.name == "INBOX"
        await pilot.press("d")
        await until(pilot, lambda: not any(m.uid == 9 for m in server.rows["INBOX"]))
        await until(pilot, lambda: not app.pending)
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(app.screen, SearchScreen) and len(app.screen.entries) == 1)
        assert app.screen.query_one("#find", Input).value == "lunch"
        await pilot.press("escape")
        await settle(pilot)
        assert type(app.screen) is MailScreen


async def test_search_the_server_is_a_separate_step(server):
    server.rows["All"] = [row(50, subject="Old thing")]
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("ctrl+f")
        await settle(pilot)
        await pilot.press(*"thing")
        await until(pilot, lambda: len(app.screen.entries) == 1)
        assert "list" not in server.calls
        await pilot.press("enter")
        await until(pilot, lambda: server.calls.count("list") == 1)
        await until(pilot, lambda: app.screen.entries and hasattr(app.screen.entries[0], "summary"))
        server.down = True
        await pilot.press("s", "ctrl+g")
        await until(pilot, lambda: any("offline" in n.message for n in app._notifications))


async def test_recent_searches_can_be_reused_and_forgotten(server):
    search.remember(ME, "from:sam")
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("ctrl+f")
        await until(pilot, lambda: getattr(app.screen, "entries", None))
        await pilot.press("enter")
        await settle(pilot)
        box = app.screen.query_one("#find", Input)
        assert box.value == "from:sam"
        await pilot.press("home", "delete")  # still edits while there is text
        assert box.value == "rom:sam"
        box.value = ""
        await until(pilot, lambda: "from:sam" in app.screen.entries)
        await pilot.press("delete")
        await until(pilot, lambda: "from:sam" not in app.screen.entries)
        assert search.load_searches(ME) == ([], [])


async def test_settings_turn_saving_off_and_delete(server):
    app = App(server)
    async with app.run_test(size=(110, 60)) as pilot:
        await pilot.press("1")
        await until(pilot, storage.total_size)
        await pilot.press("escape", "5")
        await settle(pilot)
        app.screen.query_one("#clear-saved", Button).press()
        await settle(pilot)
        assert not storage.total_size() and not app.client.store.closed
        await pilot.press("escape", "1")
        await until(pilot, storage.total_size)
        await pilot.press("escape", "5")
        await settle(pilot)
        app.screen.query_one("#save_mail", Switch).value = False
        await pilot.press("ctrl+s")
        await settle(pilot)
        assert isinstance(app.screen, HomeScreen)
        assert app.client.store.closed and not list(storage.folder_path().iterdir())
        assert config.load_config()[0]["offline"]["save_mail"] is False
        await pilot.press("1")
        await until(pilot, lambda: getattr(app.screen, "threads", None))
        assert not list(storage.folder_path().iterdir())


async def test_removing_an_account_deletes_its_mail(server):
    search.remember(ME, "private")
    app = App(server)
    async with app.run_test(size=(110, 30)) as pilot:
        await pilot.press("1")
        await until(pilot, storage.total_size)
        await pilot.press("escape", "4")
        await settle(pilot)
        await pilot.press("d")
        await settle(pilot)
        app.screen.query_one("#confirm", Button).press()
        await until(pilot, lambda: not accounts.load_accounts())
        await settle(pilot)
        assert not list(storage.folder_path().iterdir())
        assert "private" not in (config.CONFIG_DIR / "searches.json").read_text()


async def test_app_uses_the_cached_client():
    accounts.save_active(Account(ME, "gmail"))
    async with GmailApp().run_test() as pilot:
        assert isinstance(pilot.app.client, CachedClient)
