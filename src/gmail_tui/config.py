import copy
import json
import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from textual.color import Color, ColorParseError

try:
    VERSION = version("gmail-tui")
except PackageNotFoundError:
    VERSION = "dev"

CUSTOM = "custom"  # color_scheme value that uses the "theme" colors

DEFAULT_CONFIG = {
    "color_scheme": "purple",
    "theme": {
        "primary": "#9b59b6",
        "secondary": "#6c3483",
        "background": "#050226",
        "surface": "#16213e",
        "text": "#e0e0e0",
        "text_muted": "#888888",
        "border": "#9b59b6",
        "highlight": "#a855f7",
    },
    "inbox": {
        "max_results": 50,
        "refresh_seconds": 120,
        "mark_read_on_open": True,
        "lanes": False,
    },
    "compose": {
        "undo_seconds": 10,
        "markdown": False,
    },
    "offline": {
        "save_mail": True,
        "fetch_ahead": True,
        "max_mb": 200,
    },
    "notifications": {
        "desktop": "off",  # or "sender" or "subject"
        "quiet_hours": "22:00-07:00",
    },
    "keys": {},  # such as {"mail.archive": "b"}
    "calendar": {
        "week_starts_monday": True,
        "reminders": True,
        "remind_minutes": 10,
    },
    "assistant": {
        "allowed": False,  # whether Claude Code may be opened with your mail
    },
    "downloads": "~/Downloads",
}

CONFIG_DIR = Path.home() / ".config" / "gmail-tui"
CONFIG_PATH = CONFIG_DIR / "config.json"


def valid_color(value: str) -> bool:
    try:
        Color.parse(value)
    except ColorParseError:
        return False
    return True


def load_config() -> tuple[dict, str | None]:
    """Return the config merged over the defaults, and a warning if the file is bad."""
    merged = copy.deepcopy(DEFAULT_CONFIG)
    try:
        user = json.loads(CONFIG_PATH.read_text())
    except FileNotFoundError:
        return merged, None
    except (OSError, ValueError) as error:
        return merged, f"Ignoring {CONFIG_PATH}: {error}"
    if not isinstance(user, dict):
        return merged, f"Ignoring {CONFIG_PATH}: expected a JSON object"

    ignored = []
    for key, value in user.items():
        default = merged.get(key)
        if key == "keys" and isinstance(value, dict):  # tui/keys.py checks the names
            merged[key] = {n: k for n, k in value.items() if isinstance(k, str) and k.strip()}
            ignored += [f"keys.{n}" for n in value if n not in merged[key]]
            continue
        if isinstance(default, dict) and isinstance(value, dict):
            for name, item in value.items():
                if name not in default:
                    continue
                if type(item) is type(default[name]) and not (
                    isinstance(item, int) and item < 0
                ) and (key != "theme" or valid_color(item)):
                    default[name] = item
                else:
                    ignored.append(f"{key}.{name}")
        elif isinstance(default, str) and isinstance(value, str):
            merged[key] = value
        elif default is not None:
            ignored.append(key)
    # Configs from before color schemes existed only had their own colors.
    if "theme" in user and "color_scheme" not in user:
        merged["color_scheme"] = CUSTOM
    merged["inbox"]["max_results"] = max(1, merged["inbox"]["max_results"])
    warning = f"Ignoring invalid config values: {', '.join(ignored)}" if ignored else None
    return merged, warning


def save_config(cfg: dict) -> None:
    """Save settings, keeping anything else the user has in the file."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(CONFIG_PATH.read_text())
        if not isinstance(data, dict):
            raise ValueError
    except FileNotFoundError:
        data = {}
    except ValueError:
        # Unreadable, but maybe hand-edited: keep it rather than overwrite it.
        os.replace(CONFIG_PATH, CONFIG_PATH.with_suffix(".json.bak"))
        data = {}
    for key, value in cfg.items():
        # A key that was put back to its default has to go from the file too.
        if key != "keys" and isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, CONFIG_PATH.resolve())  # follow a symlink into dotfiles


def create_default_config() -> bool:
    """Write the default config. Returns False if one already exists."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(CONFIG_PATH, "x") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
    except FileExistsError:
        return False
    return True
