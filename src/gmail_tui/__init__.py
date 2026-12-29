import argparse
import sys


def _parser() -> argparse.ArgumentParser:
    from gmail_tui import config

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
        "--install-desktop", action="store_true", help="add gmail-tui to the app launcher, then exit"
    )
    parser.add_argument(
        "--remove-desktop", action="store_true", help="take it out of the app launcher, then exit"
    )
    # Used by the launcher entry.
    parser.add_argument("--in-terminal", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--link", default="", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> None:
    from gmail_tui import crash, mailto

    argv = sys.argv[1:] if argv is None else list(argv)
    link = argv.pop() if argv and mailto.is_link(argv[-1]) else ""
    args = _parser().parse_args(argv)
    sys.exit(crash.guard(lambda: _run(args, link)))


def _run(args: argparse.Namespace, link: str) -> int:
    from gmail_tui import config, launcher, mailto

    if link:
        try:
            mailto.parse(link)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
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
    link = link or launcher.unpack(args.link)
    if args.demo:
        from gmail_tui.demo import run

        return run(link)

    from gmail_tui.tui.app import GmailApp

    app = GmailApp()
    app.link = link
    app.run()
    return app.return_code or 0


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
