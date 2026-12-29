from collections.abc import Iterable

from textual.suggester import Suggester


class AddressSuggester(Suggester):
    """Completes the last address in a list, by address or by name."""

    def __init__(self, known: Iterable[str]) -> None:
        super().__init__(use_cache=False, case_sensitive=True)
        self.known = known  # may grow while the screen is open

    async def get_suggestion(self, value: str) -> str | None:
        start = value.rfind(",") + 1
        start += len(value[start:]) - len(value[start:].lstrip())
        typed = value[start:]
        if not typed:
            return None
        for address in self.known:
            # Compared piece by piece: casefold can change a text's length.
            if len(address) > len(typed) and address[:len(typed)].casefold() == typed.casefold():
                return value + address[len(typed):]
        return None
