"""Names for every key in the app, so they can be listed and changed.

A name is the screen and what the key does there, such as "mail.archive".
"""

import difflib
import importlib
import pkgutil
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, replace

from textual.app import App
from textual.binding import Binding, BindingsMap
from textual.keys import Keys, _character_to_key, format_key
from textual.screen import ModalScreen, Screen

from gmail_tui.tui import screens as screens_package

MODIFIERS = {"ctrl", "shift", "alt", "super", "meta", "hyper"}
KNOWN = {key.value for key in Keys}
# Lists, buttons and text fields need these to work at all.
FIXED = {"enter", "tab", "shift+tab", "up", "down", "ctrl+c"}
EVERYWHERE = "app"


@dataclass(frozen=True)
class Entry:
    id: str
    description: str
    action: str
    keys: tuple[str, ...]
    default: tuple[str, ...]


@dataclass(frozen=True)
class Group:
    section: str
    entries: list[Entry]
    modal: bool = False

    @property
    def title(self) -> str:
        return "Everywhere" if self.section == EVERYWHERE else self.section.replace("-", " ").capitalize()


# --- naming ---


def section_of(cls: type) -> str:
    if issubclass(cls, App):
        return EVERYWHERE
    return re.sub(r"(?<!^)(?=[A-Z])", "-", cls.__name__.removesuffix("Screen")).lower()


def _ours(cls: type) -> bool:
    return cls.__module__.startswith("gmail_tui.")


def _has_keys(cls: type) -> bool:
    return _ours(cls) and bool(cls.__dict__.get("BINDINGS"))


def _owner(cls: type) -> type | None:
    """The class whose keys a screen is listed under, also if the screen only extends it."""
    return next((c for c in cls.__mro__ if _has_keys(c)), None)


def _only_a_base(cls: type) -> bool:
    """Whether every screen made from this one adds keys, and so lists these with its own."""
    children = [c for c in _subclasses(cls) if _ours(c)]
    return bool(children) and all(_owner(c) is not cls for c in children)


def _name(cls: type) -> None:
    named, used = [], set()
    for item in cls.__dict__.get("BINDINGS", []):
        binding = item if isinstance(item, Binding) else Binding(*item)
        slug = re.sub(r"[^a-z0-9]+", "-", binding.description.lower()).strip("-")
        if slug and not binding.id:
            name = ident = f"{section_of(cls)}.{slug}"
            number = 2
            while ident in used:
                ident = f"{name}-{number}"
                number += 1
            binding = replace(binding, id=ident)
        used.add(binding.id)
        named.append(binding)
    if named:
        cls.BINDINGS = named


def _subclasses(cls: type) -> Iterator[type]:
    for child in cls.__subclasses__():
        yield child
        yield from _subclasses(child)


def _screens() -> list[type[Screen]]:
    for module in pkgutil.iter_modules(screens_package.__path__, f"{screens_package.__name__}."):
        importlib.import_module(module.name)
    return list(dict.fromkeys(_subclasses(Screen)))


def name_all(app: type[App]) -> None:
    """Give every key of the app and its screens a name. Doing it twice changes nothing."""
    for cls in (*reversed(app.__mro__), *_screens()):
        if isinstance(cls, type) and issubclass(cls, (App, Screen)):
            if _ours(cls):
                _name(cls)
            cls._merged_bindings = cls._merge_bindings()  # names reach subclasses this way


# --- listing ---


def _entries(bindings: BindingsMap, keymap: dict[str, str]) -> list[Entry]:
    found: dict[str, list[Binding]] = {}
    for _, binding in bindings:
        if binding.id and binding.description:
            found.setdefault(binding.id, []).append(binding)
    entries = []
    for ident, same in found.items():
        default = tuple(b.key for b in same)
        keys = split_keys(keymap[ident]) if ident in keymap else default
        entries.append(Entry(ident, same[0].description, same[0].action, keys, default))
    return entries


def catalog(app: App, keymap: dict[str, str] | None = None) -> list[Group]:
    """All keys by screen: first the ones that work everywhere, then by name."""
    keymap = app.cfg["keys"] if keymap is None else keymap
    groups = [Group(EVERYWHERE, _entries(type(app)._merged_bindings, keymap))]
    for cls in sorted(set(_subclasses(Screen)), key=section_of):
        if _has_keys(cls) and not _only_a_base(cls):
            entries = _entries(cls._merged_bindings, keymap)
            groups.append(Group(section_of(cls), entries, issubclass(cls, ModalScreen)))
    return groups


def screen_section(screen: Screen) -> str:
    owner = _owner(type(screen))
    return section_of(owner) if owner else ""


def split_keys(text: str) -> tuple[str, ...]:
    return tuple(
        _character_to_key(key) if len(key) == 1 else key
        for key in (part.strip() for part in text.split(",")) if key
    )


def shown(key: str) -> str:
    """The way people write a key, such as Ctrl+R."""
    *modifiers, last = key.split("+")
    name = {"enter": "Enter", "backspace": "Backspace"}.get(last) or format_key(last)
    if modifiers or len(name) > 1:
        name = name[:1].upper() + name[1:]
    return "+".join([*(m.capitalize() for m in modifiers), name])


def shown_keys(entry: Entry) -> str:
    return " ".join(shown(key) for key in entry.keys)


def key_for(app: App, ident: str) -> str:
    """The first key of an action as it is now, for texts that mention it."""
    for group in catalog(app):
        for entry in group.entries:
            if entry.id == ident and entry.keys:
                return shown(entry.keys[0])
    return "?"


# --- checking ---


def is_key(key: str) -> bool:
    *modifiers, last = key.split("+")
    if not set(modifiers) <= MODIFIERS or not last:
        return False
    if len(last) == 1 or last in KNOWN:
        return True
    try:
        unicodedata.lookup(last.replace("_", " "))
    except KeyError:
        return False
    return True


def problems(app: App, keymap: dict[str, str]) -> list[str]:
    """What's wrong with the keys someone chose, in words."""
    groups = catalog(app, keymap)
    everywhere = groups[0].entries
    names = {e.id: e for group in groups for e in group.entries}
    found = []
    for ident, text in keymap.items():
        if ident not in names:
            close = difflib.get_close_matches(ident, names, 1)
            found.append(f"there is no action called {ident}" + (f", maybe {close[0]}?" if close else ""))
        for key in split_keys(text):
            if not is_key(key):
                found.append(f"{ident}: “{key}” isn't a key")
            elif key in FIXED:
                found.append(f"{ident}: {shown(key)} is needed for moving around")
    clashes: dict[tuple[str, frozenset], str] = {}
    for group in groups:
        entries = {e.id: e for e in (*group.entries, *everywhere)}.values()
        users: dict[str, list[Entry]] = {}
        for entry in entries:
            for key in dict.fromkeys(entry.keys):
                users.setdefault(key, []).append(entry)
        for key, same in users.items():
            ids = frozenset(e.id for e in same)
            if len(ids) > 1 and any(ident in keymap for ident in ids):
                what = " and ".join(f"{e.description} ({e.id})" for e in same)
                clashes.setdefault((key, ids), f"{shown(key)} is used for both {what}")
    return found + list(clashes.values())


def clashing(app: App, ident: str, key: str) -> list[Entry]:
    """Actions that already use a key somewhere this action works."""
    groups = catalog(app)
    taken = {}
    for group in groups:
        entries = [*group.entries, *(groups[0].entries if group is not groups[0] else [])]
        if any(e.id == ident for e in entries):
            taken |= {e.id: e for e in entries if key in e.keys and e.id != ident}
    return list(taken.values())
