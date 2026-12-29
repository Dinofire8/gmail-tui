"""Secret storage and the optional Google OAuth login."""

import json
import os
from pathlib import Path

import keyring
from keyring.errors import KeyringError

from gmail_tui import config

SERVICE = "gmail-tui"
# IMAP and SMTP only accept this scope; the narrower gmail.* scopes are API-only.
SCOPES = ["https://mail.google.com/"]


class AuthError(Exception):
    """Login failed in a way the user can fix. The message is shown as is."""


# --- secrets -----------------------------------------------------------------
# The system keyring is preferred. Machines without one get a file only the
# user can read.


def _secrets_file() -> Path:
    return config.CONFIG_DIR / "secrets.json"


def _read_file() -> dict:
    try:
        data = json.loads(_secrets_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_file(data: dict) -> None:
    path = _secrets_file()
    if not data:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def save_secret(email: str, secret: str) -> bool:
    """Store a secret. Returns False if it had to go in a file, not the keyring."""
    stored = _read_file()
    try:
        keyring.set_password(SERVICE, email, secret)
    except KeyringError:
        stored[email] = secret
        _write_file(stored)
        return False
    if stored.pop(email, None) is not None:
        _write_file(stored)
    return True


def load_secret(email: str) -> str | None:
    stored = _read_file().get(email)
    if stored:
        return stored
    try:
        return keyring.get_password(SERVICE, email)
    except KeyringError as error:
        raise AuthError(f"Couldn't read the system keyring: {error}") from error


def delete_secret(email: str) -> None:
    stored = _read_file()
    if stored.pop(email, None) is not None:
        _write_file(stored)
    try:
        if keyring.get_password(SERVICE, email) is not None:
            keyring.delete_password(SERVICE, email)
    except keyring.errors.NoKeyringError:
        pass
    except KeyringError as error:
        raise AuthError(f"Couldn't remove it from the keyring: {error}") from error


# --- Google OAuth ------------------------------------------------------------


def oauth_client_file() -> Path | None:
    """The user's own Google OAuth client, if they have set one up."""
    repo = Path(__file__).parent.parent.parent / "credentials"
    for folder in (config.CONFIG_DIR, repo):
        path = folder / "credentials.json"
        if path.exists():
            return path
    return None


def google_login(email: str) -> str:
    """Sign in through the browser. Returns the token JSON to store."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    path = oauth_client_file()
    if path is None:
        raise AuthError("No Google OAuth client found (credentials.json)")
    try:
        flow = InstalledAppFlow.from_client_secrets_file(path, SCOPES)
        creds = flow.run_local_server(
            port=0,
            timeout_seconds=180,
            authorization_prompt_message=None,  # printing would garble the TUI
            login_hint=email,
            prompt="consent",  # always get a refresh token
        )
    except Exception as error:
        raise AuthError(f"Google sign-in didn't finish: {error}") from error
    return creds.to_json()


def google_access_token(email: str, secret: str) -> str:
    """A valid access token, refreshed and saved again if it had expired."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_info(json.loads(secret), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as error:
            raise AuthError("Your Google sign-in has expired. Add the account again.") from error
        except TransportError as error:
            raise OSError(f"Couldn't reach Google: {error}") from error
        save_secret(email, creds.to_json())
    return creds.token
