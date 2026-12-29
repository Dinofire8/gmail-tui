"""One list for the inboxes of every account."""

from collections.abc import Callable

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.message import Message

from gmail_tui.models import Email, Summary, Thread
from gmail_tui.tui.screens.dialogs import Pick
from gmail_tui.tui.screens.inbox import MailScreen
from gmail_tui.tui.switching import ALL, badges_for, chip, open_account
from gmail_tui.tui.tasks import in_thread
from gmail_tui.unified import INBOX, AllInboxes, in_parallel

FOLDER_TIME = 5  # seconds to wait for the folders of every account


def with_chip(badge, row: Table) -> Table:
    table = Table.grid(expand=True, padding=(0, 1, 0, 0))
    table.add_column(width=3)
    table.add_column(ratio=1)
    table.add_row(chip(badge), row)
    return table


class AllInboxesScreen(MailScreen):
    """The mail screen over an AllInboxes. Actions find their account with source_of."""

    class Arrived(Message):
        """A slow account has answered."""

    def __init__(self, clients: list) -> None:
        super().__init__("inbox", AllInboxes(clients, lambda: self.post_message(self.Arrived())))
        self.accounts = [c.account for c in clients]
        self.badges = badges_for(self.accounts)
        self.late_timer = None

    def place(self) -> str:
        return ALL

    def _show_name(self) -> None:
        self.title = "All inboxes"
        self.sub_title = " · ".join(f"{self.badges[a.email].letter} {a.email}" for a in self.accounts)

    def account_tag(self, thread: Thread) -> str:
        email = self.source_of(thread).email
        return f"{self.badges[email].letter} {email}"

    def _places(self, client, found: set[tuple[str, int]]) -> set[tuple[str, int]]:
        if client not in self.client.members:
            return set()
        slot = self.client.members.index(client)
        name = self.client.known_name(slot)
        return {(INBOX.name, self.client.uid(slot, uid)) for folder, uid in found if folder == name}

    def _same_account(self, thread: Thread) -> list[Summary]:
        slot = self.client.slot(thread.latest.uid)
        return [m for m in self.messages if self.client.slot(m.uid) == slot]

    def _unreachable(self, email: str) -> bool:
        return any(self.accounts[slot].email == email for slot in self.client.problems)

    # --- list ---

    def _arrivals(self, found: list[Summary]) -> list[Summary]:
        # UIDs only say what's newer within one account.
        newest: dict[int, int] = {}
        for message in self.messages:
            slot = self.client.slot(message.uid)
            newest[slot] = max(newest.get(slot, 0), message.uid)
        new = [m for m in found if m.unread and m.uid > newest.get(self.client.slot(m.uid), m.uid)]
        return sorted(new, key=lambda m: m.date)

    def _joined(self, found: list[Summary], more: bool) -> list[Summary]:
        messages, self.has_more = self.client.combined(self.messages)
        return [m for m in messages if (self.folder.name, m.uid) not in self.moved]

    @on(Arrived)
    def _take_late(self) -> None:
        """Add the mail of an account that took longer than the others."""
        if self.late_timer:
            self.late_timer.stop()
            self.late_timer = None
        if self.folder is None or self.loading_list or self.app.pending:
            # What it says about mail that's being changed may be out of date.
            self.late_timer = self.set_timer(0.5, self._take_late)
            return
        messages = self._joined([], False)
        self._announce(self._arrivals(messages))
        self.messages = messages
        if not self.query_text:
            self.app.mail_watch.saw(self.client, self.folder, messages)
        self._show_list()

    def _drawing(self, thread: Thread) -> Callable[[], Table]:
        badge, draw = self.badges[self.source_of(thread).email], super()._drawing(thread)
        return lambda: with_chip(badge, draw())

    def _list_notes(self) -> list[str]:
        return [
            f"{self.badges[self.accounts[slot].email].letter} {problem}"
            for slot, problem in sorted(self.client.problems.items())
        ]

    # --- reading ---

    async def show_emails(self, emails: list[Email], omitted: int, unread: set[int]) -> None:
        await super().show_emails(emails, omitted, unread)
        if self.opened:
            email = self.reading_account().email
            self.reader.border_subtitle = Text(f"{self.badges[email].letter} {email}").markup

    def _leave_reader(self, threads: list[Thread]) -> None:
        super()._leave_reader(threads)
        if self.opened is None:
            self.reader.border_subtitle = ""

    # --- navigation ---

    @work(exclusive=True, group="pick")
    async def action_folders(self) -> None:
        """The folders of every account. Choosing one opens that account."""
        answers = await in_thread(in_parallel, [c.folders for c in self.client.members], FOLDER_TIME)
        choices = [
            (account, folder) for account, folders in zip(self.accounts, answers)
            if not isinstance(folders, Exception) for folder in folders
        ]
        if not choices:
            self._error(answers[0])
            return
        index = await self.app.push_screen_wait(Pick(
            "Go to folder", [f"{self.badges[a.email].letter}  {f.label}  ({a.email})" for a, f in choices],
        ))
        if index is not None:
            open_account(self.app, *choices[index])
