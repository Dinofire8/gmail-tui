"""Which mail accounts are set up. Secrets live in auth.py, never in this file."""

import json
import os
from dataclasses import asdict, dataclass

from gmail_tui import accents, config, later, localdata


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    imap_host: str
    smtp_host: str
    app_password_url: str
    help_url: str
    domains: tuple[str, ...]
    imap_port: int = 993
    smtp_port: int = 465


PROVIDERS = {
    "gmail": Provider(
        "gmail", "Gmail", "imap.gmail.com", "smtp.gmail.com",
        "https://myaccount.google.com/apppasswords",
        "https://support.google.com/accounts/answer/185833",
        ("gmail.com", "googlemail.com"),
    ),
    "yahoo": Provider(
        "yahoo", "Yahoo", "imap.mail.yahoo.com", "smtp.mail.yahoo.com",
        "https://login.yahoo.com/account/security",
        "https://help.yahoo.com/kb/SLN15241.html",
        ("ymail.com", "rocketmail.com", "myyahoo.com"),
    ),
}


def detect_provider(email: str) -> str | None:
    domain = email.rpartition("@")[2].strip().lower()
    if domain.startswith("yahoo."):
        return "yahoo"
    for provider in PROVIDERS.values():
        if domain in provider.domains:
            return provider.id
    return None


@dataclass(frozen=True)
class Account:
    email: str
    provider_id: str
    auth: str = "password"  # or "oauth"
    name: str = ""
    signature: str = ""

    @property
    def provider(self) -> Provider:
        return PROVIDERS[self.provider_id]


def _path():
    return config.CONFIG_DIR / "accounts.json"


def load_accounts() -> list[Account]:
    """All accounts, the active one first."""
    try:
        data = json.loads(_path().read_text())
        accounts = [Account(**item) for item in data]
    except (OSError, ValueError, TypeError):
        return []
    return [a for a in accounts if a.provider_id in PROVIDERS]


def _write(accounts: list[Account]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump([asdict(a) for a in accounts], f, indent=2)
    os.replace(tmp, path)


def save_active(account: Account) -> None:
    """Add or update an account and make it the active one."""
    others = [a for a in load_accounts() if a.email != account.email]
    _write([account, *others])


def remove_account(email: str) -> None:
    _write([a for a in load_accounts() if a.email != email])
    for kind in ("scan", "edition", "autopilot", "autopilot-edit", "autopilot-run"):
        localdata.delete(kind, email)
    later.forget(email)
    accents.forget(email)
