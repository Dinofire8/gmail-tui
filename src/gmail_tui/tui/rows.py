from collections.abc import Callable

from rich.table import Table
from textual.strip import Strip
from textual.visual import RichVisual


class FixedRow(RichVisual):
    """A list row whose height is known before it's drawn.

    Textual measures every row by drawing it, which takes seconds in a long list.
    This one is only drawn once it's on screen.
    """

    def __init__(self, widget, height: int, draw: Callable[[], Table]) -> None:
        super().__init__(widget, None)
        self.height, self.draw = height, draw

    def get_height(self, rules, width: int) -> int:
        return self.height

    def render_strips(self, width, height, style, options) -> list[Strip]:
        if self._renderable is None:
            self._renderable = self.draw()
        strips = super().render_strips(width, self.height, style, options)
        return strips + [Strip.blank(width, style.rich_style)] * (self.height - len(strips))
