"""Secret storage and the optional Google OAuth login."""

import json
from pathlib import Path

import keyring
from keyring.errors import KeyringError

from gmail_tui import config
from gmail_tui.jsonfile import locked, read_json, write_json

FILE = "secrets.json"
SERVICE = "gmail-tui"
# IMAP and SMTP only accept this scope; the narrower gmail.* scopes are API-only.
SCOPES = ["https://mail.google.com/"]


class AuthError(Exception):
    """Login failed in a way the user can fix. The message is shown as is."""


# --- secrets -----------------------------------------------------------------
# The system keyring is preferred. Machines without one get a file only the
# user can read.


def _read_file() -> dict:
    return read_json(FILE, dict) or {}


def _keep(email: str, secret: str | None) -> None:
    """Put a secret in the file, or take it out."""
    if _read_file().get(email) == secret:
        return
    with locked():
        data = _read_file()
        data.pop(email, None)
        if secret is not None:
            data[email] = secret
        if data:
            write_json(FILE, data)
        else:
            (config.CONFIG_DIR / FILE).unlink(missing_ok=True)


def save_secret(email: str, secret: str) -> bool:
    """Store a secret. Returns False if it had to go in a file, not the keyring."""
    try:
        keyring.set_password(SERVICE, email, secret)
    except KeyringError:
        _keep(email, secret)
        return False
    _keep(email, None)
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
    _keep(email, None)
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
