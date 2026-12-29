"""A made-up mailbox to try the app with. Nothing here touches the network or real files."""


def run(link: str = "") -> int:
    from gmail_tui.demo.sandbox import sandbox

    with sandbox() as opened:
        from gmail_tui.demo.app import DemoApp  # only now, so that nothing remembers the real folders

        app = DemoApp(opened)
        app.link = link
        app.run()
        return app.return_code or 0
