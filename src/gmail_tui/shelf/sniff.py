"""What a file really is, going by its content, and what to be careful about."""

import zipfile
from io import BytesIO
from pathlib import PurePath

from gmail_tui.safety import DISKS, DOCUMENTS, MACROS, PAGES, PROGRAMS

MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"),
    (b"BM", "bmp"), (b"II*\0", "tiff"), (b"MM\0*", "tiff"), (b"%PDF-", "pdf"), (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"), (b"Rar!\x1a\x07", "rar"), (b"7z\xbc\xaf\x27\x1c", "7z"), (b"\x1f\x8b", "gzip"),
    (b"BZh", "bzip2"), (b"\xfd7zXZ\0", "xz"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
    (b"{\\rtf", "rtf"), (b"MZ", "program"), (b"\x7fELF", "program"), (b"\xfe\xed\xfa", "program"),
    (b"\xcf\xfa\xed\xfe", "program"), (b"\xca\xfe\xba\xbe", "program"), (b"L\0\0\0\x01\x14\x02\0", "program"),
    (b"#!", "script"), (b"ID3", "audio"), (b"OggS", "audio"), (b"fLaC", "audio"),
)
LABELS = {
    "png": "PNG picture", "jpeg": "JPEG picture", "gif": "GIF picture", "webp": "WebP picture",
    "bmp": "BMP picture", "tiff": "TIFF picture", "heic": "HEIC picture", "pdf": "PDF document",
    "zip": "ZIP archive", "office": "Office document", "rar": "RAR archive", "7z": "7-Zip archive",
    "gzip": "gzip archive", "bzip2": "bzip2 archive", "xz": "xz archive", "ole": "older Office file",
    "rtf": "rich text document", "program": "program", "script": "script", "audio": "sound",
    "video": "video", "html": "web page", "xml": "XML file", "calendar": "calendar file",
    "text": "plain text", "empty": "empty file", "unknown": "",
}
TEXTS = {"text", "html", "xml", "calendar", "script"}
OFFICE = {"office", "ole", "zip"}
EXPECTED = {
    "png": {"png"}, "jpg": {"jpeg"}, "jpeg": {"jpeg"}, "gif": {"gif"}, "webp": {"webp"}, "bmp": {"bmp"},
    "tif": {"tiff"}, "tiff": {"tiff"}, "heic": {"heic"}, "pdf": {"pdf"}, "rtf": {"rtf"},
    "zip": {"zip", "office"}, "rar": {"rar"}, "7z": {"7z"}, "gz": {"gzip"}, "tgz": {"gzip"},
    "docx": OFFICE, "xlsx": OFFICE, "pptx": OFFICE, "odt": OFFICE, "ods": OFFICE, "odp": OFFICE,
    "doc": {"ole", "office", "rtf"}, "xls": {"ole", "office"}, "ppt": {"ole", "office"},
    "txt": TEXTS, "md": TEXTS, "csv": TEXTS, "tsv": TEXTS, "json": TEXTS, "log": TEXTS,
    "ics": {"calendar"}, "html": TEXTS, "htm": TEXTS, "svg": {"xml", "html"}, "xml": {"xml", "html"},
}
MORE_PROGRAMS = {
    "sh", "bash", "zsh", "py", "pl", "rb", "php", "command", "desktop", "appimage", "run", "deb",
    "rpm", "dmg", "pkg", "app", "elf", "bin", "ps1xml", "psm1", "msp", "xll", "xpi", "crx",
}
RUNS = PROGRAMS | DISKS | MORE_PROGRAMS
MAX_DIRECTORY = 2 * 1024 * 1024  # of a zip's list of files, which can be made huge on purpose
VBA = "_VBA_PROJECT".encode("utf-16-le")


def extension(name: str) -> str:
    return PurePath(name).suffix[1:].lower().strip()


def open_zip(data: bytes) -> zipfile.ZipFile | None:
    """The archive, unless it's damaged or its list of files is suspiciously long."""
    end = data.rfind(b"PK\x05\x06", max(0, len(data) - 66_000))
    if end < 0 or int.from_bytes(data[end + 12:end + 16], "little") > MAX_DIRECTORY:
        return None
    if data[max(0, end - 20):end].startswith(b"PK\x06\x07"):  # the real length is elsewhere
        return None
    try:
        return zipfile.ZipFile(BytesIO(data))
    except Exception:
        return None


def is_text(data: bytes) -> bool:
    start = data[:4096]
    if start.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16
        return True
    if b"\0" in start:
        return False
    strange = sum(c < 32 and c not in b"\t\n\r\f\x1b" for c in start)
    return strange * 50 <= len(start)


def family(data: bytes) -> str:
    """One of the names in LABELS."""
    if not data:
        return "empty"
    start = data[:4096]
    if start.startswith(b"RIFF"):
        return {b"WEBP": "webp", b"WAVE": "audio", b"AVI ": "video"}.get(start[8:12], "unknown")
    if start[4:8] == b"ftyp":
        return "heic" if start[8:12] in (b"heic", b"heix", b"mif1", b"heif", b"avif") else "video"
    for magic, found in MAGIC:
        if start.startswith(magic) and not (len(magic) == 2 and magic in (b"BM", b"MZ") and is_text(data)):
            break
    else:
        found = ""
    if found == "zip":
        archive = open_zip(data)
        names = set(archive.namelist()) if archive else set()
        return "office" if names & {"[Content_Types].xml", "mimetype"} else "zip"
    if found:
        return found
    if not is_text(data):
        return "unknown"
    words = start.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if words.startswith(b"begin:vcalendar"):
        return "calendar"
    if words.startswith((b"<!doctype html", b"<html")) or b"<html" in words[:1000] or b"<script" in words:
        return "html"
    return "xml" if words.startswith((b"<?xml", b"<svg")) else "text"


def _has_macros(data: bytes, found: str) -> bool:
    if found == "ole":
        return VBA in data
    archive = open_zip(data) if found == "office" else None
    return archive is not None and any(n.lower().endswith("vbaproject.bin") for n in archive.namelist())


def _programs_inside(data: bytes) -> list[str]:
    archive = open_zip(data)
    return [n for n in archive.namelist() if extension(n) in RUNS | MACROS] if archive else []


def _an(words: str) -> str:
    return f"{'an' if words[0].lower() in 'aeiou' else 'a'} {words}"


def warnings(name: str, data: bytes | None) -> list[str]:
    """What to know before opening the file elsewhere. Without data, only the name can tell."""
    ends = [s[1:].lower().strip() for s in PurePath(name).suffixes]
    end = ends[-1] if ends else ""
    found = family(data) if data is not None else "unknown"
    runs = found in ("program", "script") or end in RUNS
    result = []
    if runs:
        what = "script" if found == "script" else "disk image that can hold programs" if end in DISKS else "program"
        result.append(
            f"This is a {what}. It could take over a computer when opened. "
            "Don't open it unless you were expecting exactly this."
        )
        if len(ends) > 1 and ends[-2] in DOCUMENTS:
            result.append(f"Its name is made to look like a {ends[-2].upper()} file.")
    if data is None:
        if end in MACROS:
            result.append("This kind of Office file can carry small programs (macros).")
        return result
    expected = EXPECTED.get(end)
    if expected and found not in expected and found != "empty":
        really = f"it's {_an(LABELS[found])}" if LABELS[found] else "it isn't one"
        result.append(f"The name says {end.upper()}, but going by the content {really}.")
    if end in MACROS or _has_macros(data, found):
        result.append(
            "This Office file can carry small programs (macros). If Office offers to enable "
            "content, say no unless you trust the sender."
        )
    if not runs and (end in PAGES - {"svg"} or found == "html" or end == "svg" and b"<script" in data.lower()):
        result.append("A web page can show a fake sign-in form. Don't type a password into it.")
    if found == "pdf" and (b"/JavaScript" in data or b"/Launch" in data):
        result.append("This PDF contains scripts or tries to start something, which most don't.")
    if found == "zip" and (inside := _programs_inside(data)):
        more = f" and {len(inside) - 1} more" if len(inside) > 1 else ""
        result.append(f"There's a program or a macro file inside: {inside[0]}{more}.")
    return result
