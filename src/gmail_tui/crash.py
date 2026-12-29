"""What's left after a crash: a private log, and drafts that are safe.

The log says where in the program it happened and nothing else. Error texts and
variables can hold addresses, passwords and mail, so they never get in.
"""

import platform
import sys
import sysconfig
import threading
import traceback
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from gmail_tui import config
from gmail_tui.jsonfile import write_private

KEEP = 20  # crashes in the log
FRAMES = 40
MARK = "=== "


def log_path() -> Path:
    return config.CONFIG_DIR / "crash.log"


def versions() -> str:
    try:
        textual = version("textual")
    except PackageNotFoundError:
        textual = "unknown"
    return (
        f"gmail-tui {config.VERSION}, Python {platform.python_version()}, "
        f"Textual {textual}, {platform.system()}"
    )


def _place(filename: str) -> str:
    """A path without the folders that belong to the user."""
    roots = [Path(__file__).parent.parent, *map(Path, {
        sysconfig.get_path(name) for name in ("purelib", "platlib", "stdlib")
    })]
    for root in roots:
        try:
            return str(Path(filename).relative_to(root))
        except ValueError:
            continue
    return Path(filename).name


def describe(error: BaseException, seen: set[int] | None = None) -> list[str]:
    """The kinds of errors and where they came from, the original first."""
    seen = set() if seen is None else seen
    if id(error) in seen or len(seen) > 10:
        return []
    seen.add(id(error))
    lines = []
    inner = getattr(error, "error", None)  # Textual wraps what goes wrong in a worker
    earlier = [inner, error.__cause__, None if error.__suppress_context__ else error.__context__]
    if isinstance(error, BaseExceptionGroup):
        earlier += error.exceptions
    for other in earlier:
        if isinstance(other, BaseException):
            lines += describe(other, seen)
    kind = type(error)
    code = f" {error.errno}" if isinstance(error, OSError) and isinstance(error.errno, int) else ""
    lines.append(f"{kind.__module__}.{kind.__qualname__}{code}")
    frames = [
        f"  {_place(frame.f_code.co_filename)}:{line} in {frame.f_code.co_name}"
        for frame, line in traceback.walk_tb(error.__traceback__)
    ]
    if len(frames) > FRAMES:
        frames[FRAMES // 2:-FRAMES // 2] = ["  …"]
    return lines + frames


def write(error: BaseException) -> Path | None:
    """Add a crash to the log. Returns where it is, or None if it can't be written."""
    path = log_path()
    entry = "\n".join([f"{MARK}{datetime.now():%Y-%m-%d %H:%M:%S}", versions(), *describe(error), ""])
    try:
        old = path.read_text(errors="replace").split(MARK)[1:] if path.exists() else []
        kept = [MARK + text for text in old[-(KEEP - 1):]]
        write_private(path, "".join([*kept, entry]).encode())
    except OSError:
        return None
    return path


def explain(error: BaseException, path: Path | None, drafts_safe: bool | None = True) -> str:
    """What to tell the user in the terminal. None for drafts if there is nothing to say."""
    lines = ["Sorry, gmail-tui ran into a problem and had to close."]
    if drafts_safe:
        lines.append("Your drafts and unsent messages are safe. You'll find them when you open it again.")
    elif drafts_safe is False:
        lines.append("What you typed last couldn't be saved. Earlier versions of the draft are safe.")
    if path:
        lines += [
            f"What went wrong is noted in {path}",
            "It says where in the program it happened, with no mail, addresses or passwords.",
        ]
    else:
        lines += ["This is what went wrong:", *describe(error)]
    return "\n".join(lines)


def _in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is not None:
        write(args.exc_value)


def guard(run) -> int:
    """Run something and return its exit code, turning a crash into an explanation."""
    before, threading.excepthook = threading.excepthook, _in_thread  # the usual one prints on the screen
    try:
        return run() or 0
    except Exception as error:
        print(explain(error, write(error)), file=sys.stderr)
        return 1
    finally:
        threading.excepthook = before
