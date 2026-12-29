"""What the command palette (Ctrl+P) offers."""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial

from rich.text import Text
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.fuzzy import FuzzySearch

from gmail_tui import accounts
from gmail_tui.client import Folder
from gmail_tui.config import save_config
from gmail_tui.tui import keys
from gmail_tui.tui.tasks import in_thread

WIDTH = 10  # of the column with keys


@dataclass(frozen=True)
class Command:
    name: str
    run: Callable
    key: str = ""
    listed: bool = True  # also before anything is typed


def row(command: Command, matched: tuple[int, ...] = ()) -> Text:
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append(command.key.rjust(WIDTH) + "  ", "dim")
    start = len(text)
    text.append(command.name)
    for index in matched:
        text.stylize("bold underline", start + index, start + index + 1)
    return text


class Commands(Provider):
    """Everything in one provider, because Textual doesn't keep the order of several."""

    async def startup(self) -> None:
        self.folders: list[Folder] = []
        self.commands = [
            *self._actions(), *self._places(), *self._accounts(), *self._colors(), *self._others(),
        ]
        self.fuzzy = FuzzySearch()
        self.loading = asyncio.create_task(self._load_folders())

    async def shutdown(self) -> None:
        self.loading.cancel()

    async def _load_folders(self) -> None:
        """The folder list is usually known already. Don't wait long if it isn't."""
        if client := self.app.client:
            try:
                self.folders = await asyncio.wait_for(in_thread(client.folders), 2)
            except Exception:
                pass  # without a connection there are no folders to offer
        self.commands += [
            Command(f"Go to folder: {f.label}", partial(self._open_folder, f), listed=False)
            for f in self.folders
        ]

    async def discover(self) -> Hits:
        for command in self.commands:
            if command.listed:
                yield DiscoveryHit(row(command), command.run, text=command.name)

    async def search(self, query: str) -> Hits:
        await asyncio.wait([self.loading])
        for command in self.commands:
            score, matched = self.fuzzy.match(query, command.name)
            if score > 0:
                yield Hit(score, row(command, tuple(matched)), command.run, text=command.name)

    # --- what there is ---

    def _actions(self) -> Iterator[Command]:
        """The keys of the current screen, then the ones that work everywhere."""
        section = keys.screen_section(self.screen)
        seen = set()
        for group in sorted(keys.catalog(self.app), key=lambda g: g.section != section):
            if group.section not in (section, keys.EVERYWHERE):
                continue
            node = self.app if group.section == keys.EVERYWHERE else self.screen
            for entry in group.entries:
                known = entry.action.removeprefix("app.")
                if known in seen or known == "command_palette" or entry.description in ("Up", "Down"):
                    continue
                seen.add(known)
                if self.app._check_action_state(entry.action, node):
                    yield Command(
                        entry.description, partial(self.app.run_action, entry.action, node),
                        keys.shown_keys(entry).split(" ")[0],
                    )

    def _places(self) -> Iterator[Command]:
        """Everything on the home screen's menu, from anywhere else."""
        from gmail_tui.tui.screens.home import HomeScreen

        home = next((s for s in self.app.screen_stack if isinstance(s, HomeScreen)), None)
        if home is None or home is self.screen:
            return
        yield Command("Go to Home", self._go_home)
        for group in keys.catalog(self.app):
            if group.section != "home":
                continue
            for entry in group.entries:
                if entry.action.startswith("open(") and self.app._check_action_state(entry.action, home):
                    yield Command(
                        f"Go to {entry.description}", partial(self.app.run_action, entry.action, home)
                    )

    def _accounts(self) -> Iterator[Command]:
        for account in accounts.load_accounts():
            if self.app.account is None or account.email != self.app.account.email:
                yield Command(
                    f"Switch to {account.email}", partial(self._switch_account, account), listed=False
                )

    def _colors(self) -> Iterator[Command]:
        from gmail_tui.tui.screens.settings import color_schemes

        for label, name in color_schemes(self.app):
            if name != self.app.cfg["color_scheme"]:
                yield Command(f"Colors: {label}", partial(self._use_colors, name), listed=False)

    def _others(self) -> Iterator[Command]:
        yield Command("Show the welcome tour", self.app.action_welcome, listed=False)
        # Later, so the picture isn't of this palette.
        yield Command(
            "Save a picture of this screen",
            lambda: self.app.set_timer(0.2, self.app.deliver_screenshot), listed=False,
        )

    # --- doing it ---

    async def _go_home(self) -> bool:
        """Close screens until home. Stops at one that may hold unsaved work."""
        from gmail_tui.tui.screens.home import HomeScreen

        while not isinstance(self.app.screen, HomeScreen):
            if hasattr(self.app.screen, "action_close"):
                await self.app.run_action("close", self.app.screen)
                return False
            await self.app.pop_screen()
        return True

    async def _switch_account(self, account) -> None:
        # Open screens belong to the old account.
        if not await self._go_home():
            self.app.notify("Finish what's open here, then switch accounts")
            return
        accounts.save_active(account)
        self.app.use_account(account)
        await self._show_mail("inbox")

    async def _open_folder(self, folder: Folder) -> None:
        await self._show_mail(folder.role, folder)

    async def _show_mail(self, role: str, folder: Folder | None = None) -> None:
        from gmail_tui.tui.screens.inbox import MailScreen

        screen = MailScreen(role)
        screen.folder = folder  # otherwise it looks the role up
        if type(self.app.screen) is MailScreen:
            await self.app.switch_screen(screen)
        else:
            await self.app.push_screen(screen)

    def _use_colors(self, name: str) -> None:
        self.app.apply_colors(name, self.app.cfg["theme"])
        self.app.cfg["color_scheme"] = name
        try:
            save_config({"color_scheme": name})
        except OSError as error:
            self.app.notify(f"Couldn't save: {error}", severity="error", markup=False)
