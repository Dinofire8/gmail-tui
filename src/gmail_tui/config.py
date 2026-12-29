import copy
import json
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

try:
    VERSION = version("gmail-tui")
except PackageNotFoundError:
    VERSION = "dev"

DEFAULT_CONFIG = {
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
    },
    "downloads": "~/Downloads",
}

CONFIG_DIR = Path.home() / ".config" / "gmail-tui"
CONFIG_PATH = CONFIG_DIR / "config.json"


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
        if isinstance(default, dict) and isinstance(value, dict):
            for name, item in value.items():
                if name not in default:
                    continue
                if type(item) is type(default[name]) and not (
                    isinstance(item, int) and item < 0
                ):
                    default[name] = item
                else:
                    ignored.append(f"{key}.{name}")
        elif isinstance(default, str) and isinstance(value, str):
            merged[key] = value
        elif default is not None:
            ignored.append(key)
    merged["inbox"]["max_results"] = max(1, merged["inbox"]["max_results"])
    warning = f"Ignoring invalid config values: {', '.join(ignored)}" if ignored else None
    return merged, warning


def create_default_config() -> bool:
    """Write the default config. Returns False if one already exists."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(CONFIG_PATH, "x") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
    except FileExistsError:
        return False
    return True
