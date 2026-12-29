"""Reads the colors of the current Omarchy theme. Nothing is ever written there."""

import tomllib
from pathlib import Path

from textual.color import Color, ColorParseError

OMARCHY = "omarchy"  # color_scheme value that follows the system theme


def folders() -> list[Path]:
    """Where the current theme can be. Older versions kept it with the configuration."""
    return [Path.home() / place / "omarchy" / "current" for place in (".local/state", ".config")]


def _files() -> list[Path]:
    # Themes from before colors.toml only had their colors in the terminal's file.
    return [folder / "theme" / name for folder in folders() for name in ("colors.toml", "alacritty.toml")]


def available() -> bool:
    return any(path.is_file() for path in _files())


def stamp() -> tuple | None:
    """Something that changes when the theme does. None if there is no theme to read."""
    for path in _files():
        try:
            info = path.stat()
        except OSError:
            continue
        return str(path.resolve()), info.st_mtime_ns, info.st_ino
    return None


def _flat(data: dict) -> dict[str, str]:
    """The colors by their colors.toml names, also from an alacritty.toml."""
    if isinstance(colors := data.get("colors"), dict):
        names = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
        parts = {k: v for k, v in colors.items() if isinstance(v, dict)}
        data = dict(parts.get("primary", {}))
        for start, part in ((0, "normal"), (8, "bright")):
            for index, name in enumerate(names):
                data[f"color{start + index}"] = parts.get(part, {}).get(name)
    return {k: v for k, v in data.items() if isinstance(v, str)}


def contrast(one: Color, other: Color) -> float:
    """The WCAG contrast ratio, from 1 to 21."""

    def light(color: Color) -> float:
        parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color.normalized]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted((light(one), light(other)))
    return (high + 0.05) / (low + 0.05)


def _readable(color: Color, background: Color, text: Color, least: float) -> Color:
    """Move a color towards the text color until it can be read."""
    for step in range(11):
        mixed = color.blend(text, step / 10)
        if contrast(background, mixed) >= least:
            return mixed
    return text


def palette(data: dict) -> dict[str, str] | None:
    """Colors for make_theme, or None if the basic ones are missing."""
    flat = _flat(data)

    def pick(*names: str) -> Color | None:
        for name in names:
            try:
                return Color.parse(flat[name])
            except (KeyError, ColorParseError):
                continue
        return None

    background, text = pick("background", "color0"), pick("foreground", "color7")
    if background is None or text is None:
        return None
    accent = _readable(pick("accent", "blue", "color4") or text, background, text, 3)
    surface = pick("lighter_background") or background.blend(text, 0.08)
    if contrast(surface, text) < 4.5:
        surface = background.blend(text, 0.08)
    selected = next(
        (c for share in (0.35, 0.25, 0.15) if contrast(c := background.blend(accent, share), text) >= 4.5),
        surface,
    )
    colors = {
        "primary": accent,
        "secondary": selected,
        "highlight": accent,
        "background": background,
        "surface": surface,
        "text": text,
        "text_muted": _readable(pick("muted", "color8") or text, background, text, 4),
        "border": accent,
    }
    for name, sources in (
        ("error", ("red", "color1")), ("warning", ("yellow", "color3")), ("success", ("green", "color2")),
    ):
        if color := pick(*sources):
            colors[name] = color
    return {name: color.hex6 for name, color in colors.items()}


def load() -> dict[str, str] | None:
    for path in _files():
        try:
            colors = palette(tomllib.loads(path.read_text()))
        except (OSError, ValueError):
            continue
        if colors:
            return colors
    return None
