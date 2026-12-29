"""Pictures drawn with half blocks: every character is two pixels, one above the other."""

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps
from rich.style import Style
from rich.text import Text

FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "BMP")  # Pillow knows many more, with more to go wrong
MAX_PIXELS = 50_000_000  # a small file can unpack to far more than fits in memory
MAX_SIDE = 360  # more than any terminal shows


class Unreadable(Exception):
    """The picture can't be shown. The message says why."""


@dataclass
class Picture:
    width: int
    height: int
    small: Image.Image
    animated: bool = False


def read(data: bytes) -> Picture:
    try:
        image = Image.open(BytesIO(data), formats=FORMATS)  # reads only the headers
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise Unreadable(f"It's {width:,} × {height:,} pixels, which is too large to show here.")
        animated = bool(getattr(image, "is_animated", False))
        image.draft("RGB", (MAX_SIDE * 2, MAX_SIDE * 2))  # JPEGs can be read at a fraction of their size
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        image = ImageOps.exif_transpose(image).convert("RGBA")
    except Unreadable:
        raise
    except Image.DecompressionBombError:
        raise Unreadable("It has too many pixels to show here.") from None
    except Exception:  # a damaged picture can fail in any way
        raise Unreadable("This picture is damaged, or of a kind that can't be shown here.") from None
    if (image.width > image.height) != (width > height) and width != height:
        width, height = height, width  # it was lying on its side
    return Picture(width, height, image, animated)


def fit(width: int, height: int, columns: int, rows: int) -> tuple[int, int]:
    """The size in pixels that fits in that many characters. Never larger than it is."""
    share = min(1, columns / width, 2 * rows / height)
    # An even height, as every character is two pixels high.
    return max(1, round(width * share)), max(1, 2 * round(height * share / 2))


def draw(picture: Picture, columns: int, rows: int, background: str = "#000000") -> Text:
    size = fit(*picture.small.size, max(1, columns), max(1, rows))
    image = picture.small if size == picture.small.size else picture.small.resize(size)
    canvas = Image.new("RGBA", (size[0], size[1] + size[1] % 2), background)
    canvas.alpha_composite(image)
    pixels = canvas.convert("RGB").load()
    text = Text(no_wrap=True)
    for y in range(0, canvas.height, 2):
        run, last = 0, None
        for x in range(size[0]):
            pair = pixels[x, y], pixels[x, y + 1]
            if pair != last:
                if run:
                    text.append("▀" * run, _style(*last))
                run, last = 0, pair
            run += 1
        text.append("▀" * run, _style(*last))
        text.append("\n")
    text.right_crop(1)
    return text


def _style(upper: tuple, lower: tuple) -> Style:
    return Style(color="#%02x%02x%02x" % upper, bgcolor="#%02x%02x%02x" % lower)
