"""Starting Claude Code with the mail tools, and adding them to it for good."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from gmail_tui import config
from gmail_tui.assistant.server import OPENED

NAME = "gmail-tui"
TOOLS = (
    "list_accounts", "list_folders", "list_mail", "read_conversation", "open_conversation",
    "survey_inbox", "organize", "organize_senders", "undo", "suggest_rule", "save_draft",
)
SKILL = Path(__file__).parent / "SKILL.md"


def program() -> str | None:
    return shutil.which("claude")


def serve_command(demo: bool = False) -> list[str]:
    return [sys.executable, "-m", "gmail_tui", *(["--demo"] if demo else []), "--mcp"]


def guidance() -> str:
    """The skill without its header."""
    return SKILL.read_text().split("---\n", 2)[2].strip()


def command(claude: str, opened: dict | None = None, demo: bool = False) -> list[str]:
    """Claude Code with the mail tools and nothing else: no shell, files or web.

    The mail tools don't need Claude Code's own permission, because the ones that
    change mail always ask the user themselves.
    """
    first, *rest = serve_command(demo)
    server = {
        "type": "stdio", "command": first, "args": rest,
        "env": {OPENED: json.dumps(opened)} if opened else {},
    }
    return [
        claude,
        "--mcp-config", json.dumps({"mcpServers": {NAME: server}}), "--strict-mcp-config",
        "--tools", "",
        "--allowedTools", ",".join(f"mcp__{NAME}__{tool}" for tool in TOOLS),
        "--append-system-prompt", guidance(),
    ]


def folder() -> Path:
    """An empty folder to start in, so no project's instructions are read."""
    path = config.CONFIG_DIR / "assistant"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def setup() -> int:
    """Add the server and the skill to the user's Claude Code."""
    claude = program()
    if not claude:
        print("Claude Code isn't installed. See https://code.claude.com/docs/en/setup")
        return 1
    done = subprocess.run([claude, "mcp", "add", "--scope", "user", NAME, "--", *serve_command()])
    if done.returncode:
        print(f"To replace an older entry, run: claude mcp remove --scope user {NAME}")
        return done.returncode
    target = Path.home() / ".claude" / "skills" / NAME / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    text = SKILL.read_text()
    if target.exists() and target.read_text() != text:
        target.replace(target.with_suffix(".md.old"))
    target.write_text(text)
    print(f"Added the mail tools and the skill in {target.parent}. Start a new Claude Code session to use them.")
    print(f"To take them out: claude mcp remove --scope user {NAME}, and delete that folder.")
    return 0
