"""Runs the mail rules now and then while the app is open."""

import time

from gmail_tui import autopilot
from gmail_tui.autopilot_run import InboxMail, Report, run_rules
from gmail_tui.rule_text import past_tense, write_rule
from gmail_tui.tui.tasks import in_thread

FIRST = 5  # seconds after starting, so the inbox gets to load first
USUAL = 120


def _run(mail: InboxMail) -> Report | None:
    if not autopilot.exists(mail.client.account.email):
        return None
    return run_rules(mail)


class Pilot:
    def __init__(self, app) -> None:
        self.app = app
        self.busy = False
        self.due = time.monotonic() + FIRST
        self.errors: list[str] = []
        self._mail: InboxMail | None = None

    def start(self) -> None:
        self.app.set_interval(1, self.tick)

    @property
    def mail(self) -> InboxMail:
        """The open account's inbox."""
        if self._mail is None or self._mail.client is not self.app.client:
            self._mail = InboxMail(self.app.client)
        return self._mail

    def tick(self) -> None:
        if self.app.changes.held or self.app.changes.sending:
            return  # what the user just did to a message comes before any rule
        if self.app.client and not self.busy and time.monotonic() >= self.due:
            self.app.run_worker(self.run(), group="autopilot")

    def soon(self) -> None:
        """Run at the next chance, because the rules changed."""
        self.due = 0

    async def run(self) -> None:
        if self.busy or not self.app.client:
            return
        self.busy = True
        self.due = time.monotonic() + max(30, self.app.cfg["inbox"]["refresh_seconds"] or USUAL)
        mail = self.mail
        self.app.pending += 1
        try:
            report = await in_thread(_run, mail)
        except Exception as error:
            # The mail screen already says so when there's no connection.
            self.errors = [str(error) or type(error).__name__]
            return
        finally:
            self.app.pending -= 1
            self.busy = False
        if report and mail.client is self.app.client:
            self._tell(report)

    def _tell(self, report: Report) -> None:
        for error in report.errors:
            if error not in self.errors:
                self._notify(error, "warning")
        self.errors = report.errors
        rules = {r.id: r for r in autopilot.load(self.app.account.email).rules} if report.done else {}
        lines = []
        for run in report.done:
            if rule := rules.get(run.rule):
                lines.append(f"{len(run.items)} {past_tense(rule)}")
        if lines:
            self._notify(", ".join(lines) + ". Press A to see or undo it.")
            self.refresh_mail()
        for rule in report.held:
            self._notify(
                f"Paused “{write_rule(rule)}”: it wants more than {rule.cap} messages at once. "
                "Press A to decide.", "warning",
            )

    def _notify(self, text: str, severity: str = "information") -> None:
        self.app.notify(text, title="Autopilot", severity=severity, timeout=10, markup=False)

    def refresh_mail(self) -> None:
        """Let an open mail list show what changed."""
        from gmail_tui.tui.screens.inbox import MailScreen

        for screen in self.app.screen_stack:
            if isinstance(screen, MailScreen):
                screen._refresh_quietly()
