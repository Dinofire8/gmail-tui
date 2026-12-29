import argparse
import sys


def _parser() -> argparse.ArgumentParser:
    from gmail_tui import config
    from gmail_tui.completions import COMMANDS, SHELLS

    parser = argparse.ArgumentParser(
        prog="gmail-tui", description="A terminal mail client for Gmail and Yahoo.",
        epilog="gmail-tui mailto:someone@example.com starts a message to that address.",
    )
    parser.add_argument("--version", action="version", version=f"gmail-tui {config.VERSION}")
    parser.add_argument(
        "--init-config", action="store_true", help="write a config file you can edit, then exit"
    )
    parser.add_argument(
        "--demo", action="store_true", help="try the app with a made-up mailbox, without an account"
    )
    parser.add_argument(
        "--mcp", action="store_true",
        help="let an assistant such as Claude Code use your mail (it starts this itself)",
    )
    parser.add_argument(
        "--mcp-setup", action="store_true", help="add the mail tools and skill to Claude Code, then exit"
    )
    parser.add_argument(
        "--install-desktop", action="store_true", help="add gmail-tui to the app launcher, then exit"
    )
    parser.add_argument(
        "--remove-desktop", action="store_true", help="take it out of the app launcher, then exit"
    )
    parser.add_argument("--completions", choices=SHELLS, help="print completions for a shell, then exit")
    # Used by the launcher entry.
    parser.add_argument("--in-terminal", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--link", default="", help=argparse.SUPPRESS)

    commands = parser.add_subparsers(dest="command", metavar="command")
    doctor = commands.add_parser("doctor", help=COMMANDS["doctor"], description=(
        "Check that everything works. The result has no addresses, passwords or mail in it."
    ))
    doctor.add_argument(
        "--network", action="store_true", help="also connect to each account's mail servers and sign in"
    )
    for name in ("backup", "restore"):
        command = commands.add_parser(name, help=COMMANDS[name], description=(
            f"{COMMANDS[name].capitalize()}. Passwords are never part of a backup."
        ))
        command.add_argument("file")
        command.add_argument("--yes", action="store_true", help="don't ask before replacing anything")
    return parser


def main(argv: list[str] | None = None) -> None:
    from gmail_tui import crash, mailto

    argv = sys.argv[1:] if argv is None else list(argv)
    link = argv.pop() if argv and mailto.is_link(argv[-1]) else ""
    args = _parser().parse_args(argv)
    sys.exit(crash.guard(lambda: _run(args, link)))


def _run(args: argparse.Namespace, link: str) -> int:
    from gmail_tui import completions, config, launcher, mailto

    if link:
        try:
            mailto.parse(link)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
    if args.command == "doctor":
        from gmail_tui.doctor import run

        return run(args.network)
    if args.command:
        from gmail_tui import backup

        return getattr(backup, args.command)(args.file, args.yes)
    if args.completions:
        print(completions.script(args.completions), end="")
        return 0
    if args.install_desktop or args.remove_desktop or args.in_terminal:
        try:
            if args.in_terminal:
                launcher.open_terminal(link)
            return _desktop(args.install_desktop)
        except (launcher.LauncherError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
    if args.init_config:
        created = config.create_default_config()
        print(f"{'Created' if created else 'Already exists:'} {config.CONFIG_PATH}")
        return 0
    if args.mcp_setup:
        from gmail_tui.assistant import launch

        return launch.setup()
    if args.mcp:
        return _serve(args.demo)
    link = link or launcher.unpack(args.link)
    if args.demo:
        from gmail_tui.demo import run

        return run(link)

    from gmail_tui import instance
    from gmail_tui.tui.app import GmailApp

    with instance.running() as free:
        if not free:
            print("A backup is being restored. Start gmail-tui again when that's done.", file=sys.stderr)
            return 1
        app = GmailApp()
        app.link = link
        app.run()
        return app.return_code or 0


def _serve(demo: bool) -> int:
    """The mail tools. Standard output belongs to them, so nothing else may be printed there."""
    from gmail_tui import instance
    from gmail_tui.assistant import server

    if demo:
        server.run(demo=True)
        return 0
    with instance.running() as free:
        if not free:
            print("A backup is being restored. Try again when that's done.", file=sys.stderr)
            return 1
        server.run()
        return 0


def _desktop(install: bool) -> int:
    from gmail_tui import launcher

    if not install:
        removed = launcher.remove()
        print("\n".join(f"Removed {path}" for path in removed) or "It wasn't in the app launcher.")
        return 0
    for path in launcher.install():
        print(f"Added {path}")
    print(
        "It can also open mailto: links, but it isn't the default for them. To make it so, run:\n"
        "  xdg-mime default gmail-tui.desktop x-scheme-handler/mailto"
    )
    return 0
