"""A made-up mailbox to try the app with. Nothing here touches the network or real files."""


def run() -> None:
    from gmail_tui.demo.sandbox import sandbox

    with sandbox() as opened:
        from gmail_tui.demo.app import DemoApp  # only now, so that nothing remembers the real folders

        DemoApp(opened).run()
