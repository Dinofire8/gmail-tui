import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from gmail_tui import config, desktop, jsonfile, omarchy


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.data = {}

    def set_password(self, service, username, password):
        self.data[service, username] = password

    def get_password(self, service, username):
        return self.data.get((service, username))

    def delete_password(self, service, username):
        if self.data.pop((service, username), None) is None:
            raise PasswordDeleteError


@pytest.fixture(autouse=True)
def isolated(tmp_path):
    """Never touch the real config directory or keyring."""
    # Its own instance, so a test's monkeypatch.undo() can't lift the isolation.
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config" / "config.json")
    monkeypatch.setattr("gmail_tui.tui.changes.HOLD_SECONDS", 0)  # send moves right away
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    # No desktop notifications, and no look at the real system theme.
    monkeypatch.setattr(desktop, "available", lambda: False)
    monkeypatch.setattr(desktop, "_run", lambda command: None)
    monkeypatch.setattr(omarchy, "folders", lambda: [tmp_path / "omarchy" / "current"])
    monkeypatch.setattr(jsonfile, "notices", [])
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))  # for the launcher entry
    opened = []
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(previous)
    monkeypatch.undo()
