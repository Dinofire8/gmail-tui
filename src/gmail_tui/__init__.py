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
    args = parser.parse_args()
    if args.init_config:
        created = config.create_default_config()
        print(f"{'Created' if created else 'Already exists:'} {config.CONFIG_PATH}")
        return

    from gmail_tui.tui.app import GmailApp

    GmailApp().run()
