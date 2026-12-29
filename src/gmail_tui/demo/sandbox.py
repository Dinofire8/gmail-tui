"""Keeps the demo away from everything real: files, the keyring, the browser and the network."""

import socket
import sys
import tempfile
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import keyring.core
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from gmail_tui import auth, config, store

BLOCKED = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto", "socket.sendmsg"}
_state = {"closed": False, "installed": False}


class ShortMemory(KeyringBackend):
    """A keyring that forgets everything when the app closes."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()
        self.secrets: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.secrets.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.secrets[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.secrets.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


def _guard(event: str, args: tuple) -> None:
    if _state["closed"] and event in BLOCKED:
        if args and isinstance(args[0], socket.socket) and args[0].family == socket.AF_UNIX:
            return
        raise OSError("The demo never uses the network.")


def _close_network() -> None:
    if not _state["installed"]:
        sys.addaudithook(_guard)  # can't be taken out again, only switched off
        _state["installed"] = True
    _state["closed"] = True


@contextmanager
def sandbox() -> Iterator[list[str]]:
    """Use a temporary folder and an empty keyring. Gives the addresses that would have been opened."""
    opened: list[str] = []

    def remember(url: str, *args, **kwargs) -> bool:
        opened.append(url)
        return True

    # Not keyring.get_keyring(), which would go looking for the real one.
    before = (
        config.CONFIG_DIR, config.CONFIG_PATH, keyring.core._keyring_backend,
        webbrowser.open, auth.oauth_client_file,
    )
    with tempfile.TemporaryDirectory(prefix="gmail-tui-demo-", ignore_cleanup_errors=True) as folder:
        config.CONFIG_DIR = Path(folder) / "config"
        config.CONFIG_PATH = config.CONFIG_DIR / "config.json"
        keyring.core._keyring_backend = ShortMemory()
        webbrowser.open = remember
        auth.oauth_client_file = lambda: None
        _close_network()
        try:
            yield opened
        finally:
            store.delete_all()
            _state["closed"] = False
            (
                config.CONFIG_DIR, config.CONFIG_PATH, keyring.core._keyring_backend,
                webbrowser.open, auth.oauth_client_file,
            ) = before
