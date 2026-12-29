"""An entry in the desktop's app launcher, and opening the app in a terminal from there."""

import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from gmail_tui import desktop

NAME = "gmail-tui"
ENTRY = """\
[Desktop Entry]
Type=Application
Name=Gmail TUI
GenericName=Mail client
Comment=Read and write mail in the terminal
Exec="{command}" --in-terminal %u
Icon=gmail-tui
Terminal=false
Categories=Network;Email;ConsoleOnly;
Keywords=mail;email;gmail;yahoo;
MimeType=x-scheme-handler/mailto;
"""
# What each terminal needs before the command.
TERMINALS = [
    ("foot", []), ("alacritty", ["-e"]), ("ghostty", ["-e"]), ("kitty", []), ("wezterm", ["start", "--"]),
    ("konsole", ["-e"]), ("gnome-terminal", ["--"]), ("xterm", ["-e"]),
]


class LauncherError(Exception):
    """Something the user has to deal with. The message is shown as is."""


def _data_home() -> Path:
    chosen = Path(os.environ.get("XDG_DATA_HOME", ""))
    return chosen if chosen.is_absolute() else Path.home() / ".local" / "share"


def files() -> list[Path]:
    return [
        _data_home() / "applications" / f"{NAME}.desktop",
        _data_home() / "icons" / "hicolor" / "scalable" / "apps" / f"{NAME}.svg",
    ]


def command() -> str:
    """The full path of the gmail-tui command."""
    started = Path(sys.argv[0]).absolute()
    if started.name == NAME and os.access(started, os.X_OK):
        return str(started)
    beside = Path(sys.executable).parent / NAME
    if found := shutil.which(NAME) or (str(beside) if beside.exists() else None):
        return found
    raise LauncherError("Can't find the gmail-tui command. Install it first, with: uv tool install .")


def _refresh() -> None:
    """Have the desktop notice which links the entry handles."""
    if tool := shutil.which("update-desktop-database"):
        subprocess.run([tool, "-q", str(files()[0].parent)], check=False, timeout=30)


def install() -> list[Path]:
    path = command()
    if re.search(r'["`$\\\n]', path):
        raise LauncherError(f"The path {path} has characters a launcher entry can't hold.")
    entry, icon = files()
    for target in (entry, icon):
        target.parent.mkdir(parents=True, exist_ok=True)
    icon.write_bytes((Path(__file__).parent / "data" / f"{NAME}.svg").read_bytes())
    entry.write_text(ENTRY.format(command=path.replace("%", "%%")))
    _refresh()
    return [entry, icon]


def remove() -> list[Path]:
    """Delete the entry and the icon. Returns what was there."""
    found = [path for path in files() if path.exists()]
    for path in found:
        path.unlink()
    if found:
        _refresh()
    return found


# --- opening a terminal ---


def pack(link: str) -> str:
    """A link in letters and digits only: some terminals hand their command to a shell."""
    return base64.urlsafe_b64encode(link.encode("utf-8", "replace")).decode()


def unpack(text: str) -> str:
    try:
        return base64.urlsafe_b64decode(text).decode()
    except ValueError:
        return ""


def terminal_command(link: str = "") -> list[str]:
    run = [command(), *(["--link", pack(link)] if link else [])]
    if found := shutil.which("xdg-terminal-exec"):
        return [found, *run]
    chosen = os.environ.get("TERMINAL", "")
    known = dict(TERMINALS)
    for name in filter(None, [chosen, *known]):
        if found := shutil.which(name):
            return [found, *known.get(Path(name).name, ["-e"]), *run]
    raise LauncherError("No terminal was found. Set the TERMINAL variable to the one you use.")


def open_terminal(link: str = "") -> None:
    """Turn into a terminal that runs the app. Only returns if that failed."""
    try:
        line = terminal_command(link)
        os.execv(line[0], line)
    except (LauncherError, OSError) as error:
        desktop.send("gmail-tui couldn't start", str(error))
        raise LauncherError(str(error)) from error
