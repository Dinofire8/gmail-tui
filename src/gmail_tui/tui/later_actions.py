"""Snoozing and reminders in the mail list."""

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from textual import work

from gmail_tui import unified
from gmail_tui.later import (
    BACK, DUE, OWED, REPLIED, SNOOZE, WAITING, Item, lasting_key, look_up, make_item, settle,
)
from gmail_tui.models import Thread, group_threads
from gmail_tui.tui.screens.when import WhenScreen
from gmail_tui.tui.tasks import in_thread
from gmail_tui.when import exact, parse_when, presets


class LaterActions:
    """Part of MailScreen, kept apart because it only touches local reminders."""

    def _items(self, kind: str) -> list[Item]:
        return [
            item for client in unified.members(self.client)
            for item in self.app.later.all(client.account.email, kind)
        ]

    def _later_key(self, thread: Thread) -> tuple[str, str]:
        """The same conversation can be in two accounts, so the account is part of the key."""
        source = self.source_of(thread)
        return source.email, lasting_key(source.thread)

    def _item(self, kind: str, thread: Thread) -> Item | None:
        email, key = self._later_key(thread)
        return self.app.later.find(email, kind, key)

    def _make_item(self, kind: str, thread: Thread, until: float = 0) -> Item:
        source = self.source_of(thread)
        return make_item(source.email, kind, source.thread, until)

    def _clear_snooze(self, thread: Thread) -> Item | None:
        item = self._item(SNOOZE, thread)
        self.app.later.drop(item)
        return item

    # --- what the list shows ---

    def _without_snoozed(self, threads: list[Thread]) -> tuple[list[Thread], list[Thread]]:
        """Conversations back from snooze, and the rest without the snoozed ones."""
        if not self._plain_inbox():
            return [], threads
        items = {(item.account, item.key): item for item in self._items(SNOOZE)}
        back, rest = [], []
        for thread in threads:
            item = items.get(self._later_key(thread))
            if item is None:
                rest.append(thread)
            elif item.state == BACK or self._is_over(item, thread):
                back.append(thread)
        return back, rest

    @staticmethod
    def _is_over(item: Item, thread: Thread | None) -> bool:
        return item.until <= time.time() or (
            thread is not None and thread.latest.date.timestamp() > item.newest
        )

    def _later_notes(self) -> dict[str, str]:
        notes = {}
        for item in self._items(SNOOZE):
            until = datetime.fromtimestamp(item.until)
            over = item.state == BACK or item.until <= time.time()
            notes[item.account, item.key] = "back from snooze" if over else f"snoozed to {until:%b} {until.day}"
        for item in self._items(WAITING):
            notes[item.account, item.key] = {REPLIED: "replied", DUE: "no reply yet"}.get(item.state, "waiting")
        for item in self._items(OWED):
            notes[item.account, item.key] = "reply later"
        return {t.key: notes[key] for t in self.threads if (key := self._later_key(t)) in notes}

    def _later_counts(self) -> list[str]:
        if not self._plain_inbox():
            return []
        snoozed = sum(item.state != BACK for item in self._items(SNOOZE))
        overdue = sum(item.state == DUE for item in self._items(WAITING))
        return [
            f"{snoozed} snoozed" if snoozed else "",
            f"{overdue} no reply" if overdue else "",
        ]

    def _unreachable(self, email: str) -> bool:
        """Whether asking this account now would only hold up the others."""
        return False

    # --- keeping up with time and new mail ---

    @work(group="later")
    async def _look_after(self) -> None:
        if self.checking or self.folder is None or self.loading_list:
            return
        self.checking = True
        try:
            loaded = {
                self._later_key(t): t for t in group_threads(self.messages + self.returned)
            } if self.folder.role == "inbox" else {}
            changed = await self._wake_snoozed(loaded) if self._plain_inbox() else False
            changed = await self._check_waiting(loaded) or changed
        finally:
            self.checking = False
        if changed:
            self._show_list()

    async def _wake_snoozed(self, loaded: dict[tuple, Thread]) -> bool:
        woken, changed = [], False
        for item in self._items(SNOOZE):
            thread = loaded.get((item.account, item.key))
            if item.state != BACK and not self._is_over(item, thread):
                continue
            if thread is None and self._unreachable(item.account):
                continue
            if thread is None and not item.key.startswith("hash:"):
                client = unified.member(self.client, item.account)
                try:
                    found = await in_thread(look_up, client, item)
                except Exception:
                    continue  # tried again shortly
                if not self._plain_inbox() or self._items(SNOOZE).count(item) == 0:
                    continue  # things moved on while we were looking
                if not found:
                    self.app.later.drop(item)
                    self.notify(
                        f"“{item.subject}” was snoozed, but it's no longer in your inbox",
                        markup=False,
                    )
                    changed = True
                    continue
                there = unified.adopt(self.client, client, found[0][1])
                messages = [m for m in there if (self.folder.name, m.uid) not in self.moved]
                self.returned += messages
                changed = True
            if item.state != BACK:
                self.app.later.put(replace(item, state=BACK))
                woken.append((item, item.until > time.time()))
        if len(woken) == 1:
            item, early = woken[0]
            title = "New message, so it's back" if early else "Back from snooze"
            self.notify(item.subject, title=title, markup=False)
        elif woken:
            self.notify(f"{len(woken)} conversations are at the top", title="Back from snooze")
        return changed or bool(woken)

    async def _check_waiting(self, loaded: dict[tuple, Thread]) -> bool:
        changed = False
        for item in self._items(WAITING):
            if item.state == REPLIED:
                continue
            thread = loaded.get((item.account, item.key))
            reply = settle(self.app.later, item, thread.messages) if thread else None
            overdue = item.state != DUE and item.until <= time.time()
            if not reply and overdue and not self._unreachable(item.account):
                client = unified.member(self.client, item.account)
                try:
                    found = await in_thread(look_up, client, item)
                except Exception:
                    continue
                if item not in self._items(WAITING):
                    continue
                reply = settle(self.app.later, item, [m for _, ms in found for m in ms])
                if not reply:
                    self.app.later.put(replace(item, state=DUE))
                    self.notify(
                        f"{item.who}: {item.subject}\nW shows who you're waiting on",
                        title="No reply yet", timeout=10, markup=False,
                    )
                    changed = True
            if reply:
                self.notify(item.subject, title="You got the reply", timeout=8, markup=False)
                changed = True
        return changed

    def on_unmount(self) -> None:
        # Once you've seen it, a conversation goes back to its place by date.
        for item in self._items(SNOOZE):
            if item.state == BACK and (item.account, item.key) in self.revisited:
                self.app.later.drop(item)

    # --- actions ---

    def snooze_threads(self, threads: list[Thread], when: datetime) -> Callable[[], int]:
        """Hide conversations until a time. Returns a function that undoes it."""
        later = self.app.later
        before = [(thread, self._item(SNOOZE, thread)) for thread in threads]
        for thread in threads:
            later.put(self._make_item(SNOOZE, thread, when.timestamp()))
            self.revisited.discard(self._later_key(thread))
        self._leave_reader(threads)
        self._show_list()

        def undo() -> int:
            for thread, item in before:
                later.put(item) if item else later.drop(self._item(SNOOZE, thread))
            self._show_list(threads[0].key)
            return len(threads)

        return undo

    @work(exclusive=True, group="pick")
    async def action_snooze(self) -> None:
        threads = self._targets()
        if not threads:
            return
        if self.folder.role != "inbox":
            self.notify("Only inbox mail can be snoozed")
            return
        what = f"“{threads[0].latest.subject}”" if len(threads) == 1 else f"{len(threads)} conversations"
        when = await self.app.push_screen_wait(WhenScreen(f"Snooze {what} until", presets()))
        if when is None:
            return
        self.marked.clear()
        self.undos.append(self.snooze_threads(threads, when))
        self.notify(f"Snoozed until {exact(when)}, in this app only. U to undo", timeout=5)

    @work(exclusive=True, group="pick")
    async def action_remind(self) -> None:
        threads = self._targets()
        if not threads:
            return
        when = await self.app.push_screen_wait(WhenScreen(
            "Remind me if there's no reply by",
            [(text.capitalize(), parse_when(text)) for text in ("tomorrow", "3 days", "1 week", "2 weeks")],
            "The reminder shows up here, while gmail-tui is running.",
        ))
        if when is None:
            return
        for thread in threads:
            self.app.later.put(self._make_item(WAITING, thread, when.timestamp()))
        self.marked.clear()
        self._show_list()
        self.notify(f"You'll be reminded {exact(when)}. W shows the list", timeout=5)

    def action_snoozed(self) -> None:
        from gmail_tui.tui.screens.later import SnoozedScreen

        self.app.push_screen(SnoozedScreen(self.client), lambda _: self._later_closed())

    def action_waiting(self) -> None:
        from gmail_tui.tui.screens.later import WaitingScreen

        self.app.push_screen(WaitingScreen(self.client), lambda _: self._later_closed())

    def _later_closed(self) -> None:
        if self.folder:
            self._show_list()
            self._look_after()
