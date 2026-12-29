import argparse


def main() -> None:
    from gmail_tui import config

    parser = argparse.ArgumentParser(
        prog="gmail-tui", description="A terminal mail client for Gmail and Yahoo."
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
    args = parser.parse_args()
    if args.mcp:
        from gmail_tui.assistant import server

        server.run(demo=args.demo)
        return
    if args.mcp_setup:
        from gmail_tui.assistant import launch

        raise SystemExit(launch.setup())
    if args.demo:
        from gmail_tui.demo import run

        run()
        return
    if args.init_config:
        created = config.create_default_config()
        print(f"{'Created' if created else 'Already exists:'} {config.CONFIG_PATH}")
        return

    from gmail_tui.tui.app import GmailApp

    GmailApp().run()
