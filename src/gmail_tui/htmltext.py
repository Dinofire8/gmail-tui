"""HTML mail as readable text: headings, lists, tables, quotes and links survive."""

import re
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser

from rich.cells import cell_len

from gmail_tui import links as web
from gmail_tui.plaintext import clean

RULE = "─" * 40
MAX_TABLE = 64  # wider ones are listed row by row
MAX_DEPTH = 40  # tables inside tables


@dataclass
class Mark:
    """A style over part of the text. A link also has its address."""

    start: int
    end: int
    style: str
    url: str = ""
    anchor: int = field(default=0, repr=False, compare=False)  # which <a> it came from


@dataclass
class Page:
    text: str = ""
    marks: list[Mark] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)
    pixels: list[str] = field(default_factory=list)  # images that only exist to report back


class _Flow:
    """Collects text, turning tag soup into tidy lines."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0
        self.gap = 0  # line breaks owed before the next text
        self.space = False
        self.marks: list[Mark] = []
        self.styles: list[tuple[str, str, int]] = []  # style, url, anchor number
        self.lists: list[list] = []  # [ordered, count, started]
        self.marker = ""
        self.quotes = 0
        self.last_quotes = 0
        self.linked = False

    def _put(self, text: str) -> None:
        self.parts.append(text)
        self.size += len(text)

    def block(self, lines: int = 1) -> None:
        if not self.marker:  # the bullet stays on the line of its text
            self.gap = max(self.gap, lines)
        self.space = False

    def line_break(self) -> None:
        self.gap = min(2, self.gap + 1)
        self.space = False

    def _start_line(self) -> None:
        if self.size:
            shared = "> " * min(self.quotes, self.last_quotes)
            self._put(("\n" + shared.rstrip()) * (self.gap - 1) + "\n")
        self._put("> " * self.quotes)
        depth = len(self.lists)
        if self.marker:
            self._put("  " * (depth - 1) + self.marker)
        elif depth:
            self._put("  " * depth)
        self.gap, self.marker, self.space = 0, "", False
        self.last_quotes = self.quotes

    def write(self, text: str, styles) -> None:
        """Add text that has no line breaks in it."""
        body = text.strip(" ")
        if not body:
            self.space = self.space or bool(text)
            return
        if self.gap or not self.size:
            self._start_line()
        elif self.space or text[0] == " ":
            self._put(" ")
        start = self.size
        self._put(body)
        self.space = text[-1] == " "
        self._mark(start, styles)

    def write_raw(self, line: str, styles=()) -> int:
        """Add a finished line as it is. Returns where it starts."""
        self.gap = max(self.gap, 1)
        self._start_line()
        start = self.size
        self._put(line)
        self.gap = 1
        self._mark(start, styles)
        return start

    def _mark(self, start: int, styles) -> None:
        for style, url, number in styles:
            last = next((m for m in reversed(self.marks[-8:]) if m.style == style), None)
            if last and last.anchor == number and (url or last.end >= start - 1):
                last.end = self.size
            else:
                self.marks.append(Mark(start, self.size, style, url, number))

    def insert(self, text: str, marks: list[Mark], gap: int = 1) -> None:
        """Add text laid out elsewhere, such as a table."""
        if not text:
            return
        self.block(gap)
        old, new = [], []
        position = 0
        for line in text.split("\n"):
            if line:
                old.append(position)
                new.append(self.write_raw(line))
            else:
                self.gap = 2
            position += len(line) + 1
        for mark in marks:
            i = max(0, bisect_right(old, mark.start) - 1)
            j = max(0, bisect_right(old, max(mark.start, mark.end - 1)) - 1)
            moved = replace(
                mark, start=mark.start - old[i] + new[i], end=mark.end - old[j] + new[j]
            )
            self.marks.append(moved)
        self.block(gap)

    def result(self) -> tuple[str, list[Mark]]:
        return "".join(self.parts), self.marks


@dataclass
class _Cell:
    flow: _Flow
    header: bool = False
    span: int = 1


class _Table:
    def __init__(self) -> None:
        self.rows: list[list[_Cell]] = []
        self.cell: _Cell | None = None


def _pad(text: str, width: int, right: bool) -> tuple[str, int]:
    space = " " * max(0, width - cell_len(text))
    return (space + text, len(space)) if right else (text + space, 0)


NUMBER = re.compile(r"[-+]?[$€£¥]?\s?[-+]?[\d.,]+\s?[%€£]?$")


def _lay_out(table: _Table) -> tuple[str, list[Mark], bool]:
    """Line up real tables; run layout tables together. True for a real table."""
    rows, headers = [], []
    for cells in table.rows:
        row = []
        for cell in cells:
            row.append((*cell.flow.result(), cell.flow.linked))
            row.extend([("", [], False)] * (cell.span - 1))
        if any(text for text, _, _ in row):
            rows.append(row)
            headers.append(any(c.header for c in cells) and all(
                c.header or not c.flow.size for c in cells
            ))
    if not rows:
        return "", [], False
    count = max(map(len, rows))
    for row in rows:
        row.extend([("", [], False)] * (count - len(row)))
    used = [i for i in range(count) if any(row[i][0] for row in rows)]
    rows = [[row[i] for i in used] for row in rows]
    single = all("\n" not in text for row in rows for text, _, _ in row)
    out, marks, size = [], [], 0

    def add(text: str, inner: list[Mark], shift: int = 0) -> None:
        nonlocal size
        marks.extend(replace(m, start=m.start + size + shift, end=m.end + size + shift) for m in inner)
        out.append(text)
        size += len(text)

    if single and len(rows) > 1 and len(used) > 1:
        # A linked cell leaves room for the link number the reader adds.
        widths = [
            max(cell_len(row[i][0]) + 5 * (row[i][2] and i < len(used) - 1) for row in rows)
            for i in range(len(used))
        ]
        body = [row for row, header in zip(rows, headers) if not header]
        right = [
            bool(body) and all(NUMBER.match(row[i][0]) or not row[i][0] for row in body)
            for i in range(len(used))
        ]
        if sum(widths) + 2 * (len(widths) - 1) <= MAX_TABLE:
            for number, row in enumerate(rows):
                if number:
                    add("\n", [])
                last = max(i for i, item in enumerate(row) if item[0])
                for i, (text, inner, _) in enumerate(row[:last + 1]):
                    padded, shift = _pad(text, widths[i], right[i])
                    add(padded.rstrip(" ") if i == last else padded + "  ", inner, shift)
                if number == 0 and headers[0]:
                    add("\n", [])
                    add("  ".join("─" * width for width in widths), [])
            marks.insert(0, Mark(0, size, "table"))
            return "".join(out), marks, True
        if headers[0]:
            names = [text for text, _, _ in rows[0]]
            for number, row in enumerate(rows[1:]):
                if number:
                    add("\n\n", [])
                first = True
                for name, (text, inner, _) in zip(names, row):
                    if text:
                        add(("" if first else "\n") + (f"{name}: " if name else ""), [])
                        add(text, inner)
                        first = False
            return "".join(out), marks, True

    for number, row in enumerate(rows):
        row = [item for item in row if item[0]]
        together = all("\n" not in t for t, _, _ in row) and sum(len(t) + 2 for t, _, _ in row) <= 90
        if number:
            tall = any("\n" in t for t, _, _ in row)
            add("\n\n" if tall else "\n", [])
        for i, (text, inner, _) in enumerate(row):
            if i:
                add("  " if together else "\n", [])
            add(text, inner)
    return "".join(out), marks, False


class _Parser(HTMLParser):
    SKIP = {"script", "style", "head", "title", "template"}
    BLOCK = {
        "p", "div", "tr", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "section",
        "article", "header", "footer", "pre", "center", "address", "dl", "dt", "dd", "figure",
        "figcaption", "main", "nav", "aside", "form", "fieldset", "table",
    }
    PARAGRAPH = {
        "p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "ul", "ol", "dl", "table",
    }
    STYLES = {
        "b": "bold", "strong": "bold", "i": "italic", "em": "italic", "s": "strike",
        "strike": "strike", "del": "strike", "u": "underline", "code": "code", "tt": "code",
        "kbd": "code", "pre": "code",
        "h1": "h1", "h2": "h2", "h3": "h3", "h4": "h4", "h5": "h5", "h6": "h6",
    }
    VOID = {"br", "img", "hr", "input", "meta", "link", "wbr", "col", "area", "source", "base"}

    def __init__(self, hide: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.hide = hide
        self.flow = _Flow()
        self.flows = [self.flow]
        self.tables: list[_Table] = []
        self.too_deep = 0
        self.links: list[tuple[str, str]] = []
        self.pixels: list[str] = []
        self.skip = 0
        self.hidden: list | None = None  # [tag, depth] of an element that isn't displayed
        self.pre = 0
        self.href: str | None = None
        self.link_text: list[str] = []
        self.anchor = 0
        self.stray_item = False

    # --- tags ---

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        if tag == "img":
            self._image(attrs)
        if self.hidden:
            if tag == self.hidden[0]:
                self.hidden[1] += 1
            return
        if self.hide and tag not in self.VOID and tag != "body" and _is_hidden(attrs):
            self.hidden = [tag, 1]
            return
        if tag == "body":
            self.skip = 0  # an unclosed <head> must not swallow the message
        elif tag in self.SKIP:
            self.skip += 1
        if self.skip:
            return
        if tag == "table":
            self._open_table()
        elif tag == "tr":
            self._open_row()
        elif tag in ("td", "th"):
            self._open_cell(tag, attrs)
        elif tag == "br":
            self.flow.line_break()
        elif tag == "hr":
            self.flow.write_raw(RULE)
        elif tag == "li":
            self._open_item()
        elif tag == "a":
            self.end_link()
            self.href = web.tidy(attrs.get("href", ""))
            if self.href.lower().startswith(("http://", "https://")):
                self.anchor += 1
                self.flow.styles.append(("link", self.href, self.anchor))
        elif tag == "img" and attrs.get("alt"):
            self.handle_data(attrs["alt"])
        if tag in self.BLOCK and tag not in ("table", "tr"):
            nested = tag in ("ul", "ol") and self.flow.lists
            self.flow.block(2 if tag in self.PARAGRAPH and not nested else 1)
        if tag in ("ul", "ol"):
            start = attrs.get("start", "")
            count = int(start) - 1 if start.isascii() and start.isdigit() and len(start) < 7 else 0
            self.flow.lists.append([tag == "ol", count, False])
        elif tag == "blockquote":
            self.flow.quotes = min(9, self.flow.quotes + 1)
        elif tag == "pre":
            self.pre += 1
        if tag in self.STYLES and len(self.flow.styles) < 30:
            self.flow.styles.append((self.STYLES[tag], "", 0))

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[0]:
                self.hidden[1] -= 1
                if not self.hidden[1]:
                    self.hidden = None
            return
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in self.STYLES:
            self._end_style(self.STYLES[tag])
        if tag == "a":
            self.end_link()
        elif tag == "table":
            self._close_table()
        elif tag in ("td", "th"):
            self._close_cell()
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
        elif tag == "li":
            self.flow.marker = ""
            if self.stray_item:
                self.flow.lists.clear()
                self.stray_item = False
            self.flow.block()
        elif tag in ("ul", "ol") and self.flow.lists:
            self.flow.marker = ""
            self.flow.lists.pop()
        elif tag == "blockquote":
            self.flow.quotes = max(0, self.flow.quotes - 1)
        if tag in self.BLOCK and tag not in ("table", "tr"):
            nested = tag in ("ul", "ol") and self.flow.lists
            self.flow.block(2 if tag in self.PARAGRAPH and not nested else 1)

    def _end_style(self, style: str) -> None:
        styles = self.flow.styles
        for i in range(len(styles) - 1, -1, -1):
            if styles[i][0] == style:
                del styles[i]
                return

    def _open_item(self) -> None:
        flow = self.flow
        flow.marker = ""
        flow.block()
        if not flow.lists:
            flow.lists.append([False, 0, False])  # an item without a list
            self.stray_item = True
        elif flow.lists[-1][2]:
            flow.gap = min(flow.gap, 1)
        flow.lists[-1][1] += 1
        flow.lists[-1][2] = True
        ordered, count, _ = flow.lists[-1]
        flow.marker = f"{count}. " if ordered else "• "

    def end_link(self):
        if self.href and self.href.lower().startswith(("http://", "https://")):
            text = " ".join("".join(self.link_text).split())
            self.links.append((clean(text), self.href))
            for flow in self.flows:
                flow.styles = [s for s in flow.styles if s[0] != "link"]
        self.href = None
        self.link_text = []

    # --- tables ---

    def _open_table(self) -> None:
        if len(self.tables) >= MAX_DEPTH:
            self.too_deep += 1
            self.flow.block()
        else:
            self.tables.append(_Table())

    def _open_row(self) -> None:
        if self.too_deep or not self.tables:
            self.flow.block()
            return
        self._close_cell()
        self.tables[-1].rows.append([])

    def _open_cell(self, tag: str, attrs: dict) -> None:
        if self.too_deep or not self.tables:
            self.flow.space = True
            return
        self._close_cell()
        table = self.tables[-1]
        if not table.rows:
            table.rows.append([])
        span = attrs.get("colspan", "")
        table.cell = _Cell(
            _Flow(), tag == "th", int(span) if re.fullmatch(r"[1-9]|1\d", span) else 1
        )
        table.rows[-1].append(table.cell)
        self.flow = table.cell.flow
        self.flows.append(self.flow)
        if tag == "th":
            self.flow.styles.append(("bold", "", 0))

    def _close_cell(self) -> None:
        if self.too_deep or not self.tables or not self.tables[-1].cell:
            return
        self.tables[-1].cell = None
        self.flows.pop()
        self.flow = self.flows[-1]

    def _close_table(self) -> None:
        if self.too_deep:
            self.too_deep -= 1
            self.flow.block()
            return
        if not self.tables:
            return
        self._close_cell()
        text, marks, real = _lay_out(self.tables.pop())
        self.flow.linked = self.flow.linked or any(m.style == "link" for m in marks)
        self.flow.insert(text, marks, 2 if real or "\n" in text else 1)

    # --- content ---

    def _image(self, attrs: dict) -> None:
        url = web.tidy(attrs.get("src", ""))
        if not url.lower().startswith(("http://", "https://")):
            return
        style = re.sub(r"\s", "", attrs.get("style", "").lower())
        tiny = [
            attrs.get(side, "").strip().removesuffix("px") in ("0", "1")
            or bool(re.search(rf"(^|;){side}:[01](px)?(!important)?(;|$)", style))
            for side in ("width", "height")
        ]
        if all(tiny) or self.hidden or _is_hidden(attrs) or PIXEL.search(url):
            self.pixels.append(url)

    def handle_data(self, data):
        if self.skip or self.hidden:
            return
        styles = [style for flow in self.flows for style in flow.styles]
        if self.pre:
            for number, line in enumerate(clean(data, multiline=True).split("\n")):
                if number:
                    self.flow.line_break()
                if not line.strip():
                    continue
                if self.flow.gap or not self.flow.size:
                    self.flow.write_raw(line.rstrip(), styles)
                    self.flow.gap, self.flow.space = 0, line[-1] == " "
                else:
                    self.flow.write(line, styles)
        else:
            self.flow.write(clean(re.sub(r"\s+", " ", data), multiline=True), styles)
        if self.href is not None:
            self.link_text.append(data)
            self.flow.linked = True

    def finish(self) -> Page:
        self.close()
        self.end_link()
        self.too_deep = 0
        while self.tables:
            self._close_table()
        text, marks = self.flow.result()
        return Page(text, marks, self.links, list(dict.fromkeys(self.pixels)))


# Open trackers that don't bother to be small.
PIXEL = re.compile(
    r"/(wf|track|trk|e)/open(\.php)?\b|/open\.aspx\b|/track/open|//[^/]*\b(mailtrack\.io|emltrk\.com)/"
    r"|/(pixel|beacon|spacer-track)\.(gif|png)\b", re.I,
)


def _is_hidden(attrs: dict) -> bool:
    if "hidden" in attrs:
        return True
    style = re.sub(r"\s", "", attrs.get("style", "").lower())
    return "display:none" in style or "visibility:hidden" in style or (
        "max-height:0" in style and "overflow:hidden" in style and "max-height:0." not in style
    )


def read_html(html: str) -> Page:
    parser = _Parser()
    parser.feed(html)
    if parser.hidden:  # never closed, so it would have taken the rest of the message with it
        parser = _Parser(hide=False)
        parser.feed(html)
    return parser.finish()


def html_to_text(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Return readable text and the (label, url) links found in it."""
    page = read_html(html)
    return page.text, page.links
