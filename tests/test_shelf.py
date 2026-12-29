import io
import threading
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from PIL import Image

from gmail_tui import store as storage
from gmail_tui.accounts import Account
from gmail_tui.client import MailError
from gmail_tui.demo.client import DemoClient, Mailbox
from gmail_tui.demo.letters import Letter, picture
from gmail_tui.offline import CachedClient
from gmail_tui.shelf import picture as pictures
from gmail_tui.shelf import sniff
from gmail_tui.shelf.files import (
    ARCHIVES, CALENDAR, DOCUMENTS, OTHER, PICTURES, SHEETS, File, arrange, files_in, pile_up,
)
from gmail_tui.shelf.index import Shelf, coverage, decode
from gmail_tui.shelf.preview import MAX_LINES, preview
from gmail_tui.shelf.structure import answers, files_of

ME = "robin@example.com"
NOW = datetime.now().replace(microsecond=0)
GO = threading.Event()


def letter(number, *files, sender="Ann <ann@example.org>", home="INBOX", days=None, **more):
    when = NOW - timedelta(days=number if days is None else days)
    return Letter(sender, f"Letter {number}", "Hello", when, home=home, files=list(files), **more)


def client(*mail, provider="gmail", saving=True):
    server = DemoClient(Account(ME, provider), Mailbox(ME, list(mail)))
    return CachedClient(server, storage.open_store(ME) if saving else storage.no_store(), False)


def look(shelf, budget=10_000, stopped=GO):
    seen = []
    shelf.look_back(budget, lambda *n: seen.append(n), stopped)
    return seen


def names(shelf):
    return sorted(e.file.name for e in shelf.entries())


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("gmail_tui.shelf.index.PAUSE", 0)


# --- BODYSTRUCTURE ---


def structure(text, *literals):
    """The files in an answer that has {} where the server sent a literal."""
    pieces = f"4 (UID 9 BODYSTRUCTURE {text})".split("{}")
    data = [
        (f"{piece}{{{len(literal)}}}".encode(), literal) for piece, literal in zip(pieces, literals)
    ] + [pieces[-1].encode()]
    [(number, answer)] = answers(data)
    assert number == 4 and answer["UID"] == b"9"
    return files_of(answer["BODYSTRUCTURE"])


TEXT = '("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "7BIT" 10 1 NIL NIL NIL)'


def test_structure_of_mixed_mail_counts_sections_like_imap():
    found = structure(
        f'(({TEXT}("TEXT" "HTML" NIL NIL NIL "7BIT" 20 1 NIL NIL NIL) "ALTERNATIVE" NIL NIL NIL)'
        '("IMAGE" "PNG" ("NAME" "logo.png") "<a@b>" NIL "BASE64" 780 NIL ("INLINE" NIL) NIL)'
        '("APPLICATION" "PDF" ("NAME" "x.pdf") NIL NIL "BASE64" 7800 NIL ("ATTACHMENT" ("FILENAME" "the plan.pdf")) NIL)'
        ' "MIXED" ("BOUNDARY" "x") NIL NIL)'
    )
    assert [(f.section, f.name, f.size, f.inline) for f in found] == [
        ("2", "logo.png", 570, True), ("3", "the plan.pdf", 5700, False),
    ]
    assert found[0].embedded and not found[1].embedded


def test_structure_with_literals_and_foreign_names():
    found = structure(
        '((("APPLICATION" "ZIP" ("NAME" {}) NIL NIL "BASE64" 78 NIL ("ATTACHMENT" ("FILENAME" {})) NIL)'
        ' "RELATED" NIL NIL NIL)'
        '("TEXT" "CSV" NIL NIL NIL "QUOTED-PRINTABLE" 30 2 NIL ("ATTACHMENT" ("FILENAME*0*" "utf-8\'\'caf%C3%A9" "FILENAME*1" " list.csv")) NIL)'
        '("APPLICATION" "PDF" ("NAME" "=?utf-8?q?=C3=BCber=2Epdf?=") NIL NIL "BASE64" 78 NIL NIL NIL) "MIXED" NIL NIL NIL)',
        b'odd ) "name.zip', b'odd ) "name.zip',
    )
    assert [(f.section, f.name) for f in found] == [
        ("1.1", 'odd ) "name.zip'), ("2", "café list.csv"), ("3", "über.pdf"),
    ]


def test_structure_of_an_attached_message_isnt_looked_into():
    inner = f'(({TEXT}("IMAGE" "PNG" ("NAME" "in.png") NIL NIL "BASE64" 78 NIL NIL NIL) "MIXED" NIL NIL NIL)'
    found = structure(
        f'({TEXT}("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 900 (NIL "Old" NIL NIL NIL NIL NIL NIL NIL NIL) {inner[1:]} 30'
        ' NIL ("ATTACHMENT" ("FILENAME" "old mail.eml")) NIL) "MIXED" NIL NIL NIL)'
    )
    assert [(f.section, f.name, f.size) for f in found] == [("2", "old mail.eml", 900)]


def test_structure_that_makes_no_sense_is_survived():
    assert files_of(None) == files_of([]) == files_of([[[[]]]]) == files_of([b"TEXT"]) == []
    deep = []
    for _ in range(5000):
        deep = [deep]
    assert files_of(deep) == []
    assert answers([b"1 (UID 3 BODYSTRUCTURE ((((", b")", None]) == []
    assert structure("NIL") == []


def test_names_cant_touch_the_terminal():
    bad = structure('("IMAGE" "PNG" NIL NIL NIL "7BIT" 5 NIL ("ATTACHMENT" ("FILENAME" "a\x1b[31m\u202egnp.exe")) NIL)')
    assert bad[0].name == "a[31mgnp.exe"


# --- saved mail and the server ---


def test_saved_mail_first_then_the_server_agree():
    mail = client(
        letter(1, ("a.png", "image/png", picture()), ("b.csv", "text/csv", b"x,y\n1,2\n")),
        letter(2), letter(3, ("c.pdf", "application/pdf", b"%PDF-1.4"), home=""),
    )
    shelf = Shelf(mail)
    assert shelf.entries() == [] and coverage([shelf]) == ""
    [first] = [m for m in mail.list_messages("INBOX", 10)[0] if m.subject == "Letter 1"]
    mail.read_thread("INBOX", [first.uid], first.thread_key)
    assert not shelf.read_saved(GO)
    saved = {e.file.name: e for e in shelf.entries()}
    assert sorted(saved) == ["a.png", "b.csv"] and saved["a.png"].file.digest
    assert not shelf.read_saved(GO)  # nothing is read twice
    assert coverage([shelf]) == ""

    look(shelf)
    assert names(shelf) == ["a.png", "b.csv", "c.pdf"]
    assert coverage([shelf]) == "Looked at all 3 messages"
    entry = next(e for e in shelf.entries() if e.file.name == "a.png")
    assert entry.file.digest and len(entry.copies) == 2  # in the inbox and All Mail
    from_server = files_of(answers(mail.inner._run(
        lambda conn: (mail.inner._select(conn, "INBOX"), conn.uid("FETCH", str(first.uid), "(BODYSTRUCTURE)"))[1][1]
    ))[0][1]["BODYSTRUCTURE"])
    for ours, theirs in zip(files_in(mail.inner.mailbox.items[first.uid].raw), from_server, strict=True):
        assert (ours.name, ours.section, ours.encoded) == (theirs.name, theirs.section, theirs.encoded)
        assert abs(ours.size - theirs.size) < 10


def test_only_the_asked_for_part_is_downloaded():
    data = bytes(range(256)) * 9
    mail = client(letter(1, ("note.txt", "text/plain", "Grüße\n".encode()), ("b.bin", "application/x-b", data)))
    shelf = Shelf(mail)
    look(shelf)
    asked = []
    whole = mail.inner._connect().uid
    mail.inner._conn.uid = lambda *args: asked.append(args) or whole(*args)
    content = {e.file.name: shelf.content(e) for e in shelf.entries()}
    assert content["b.bin"] == data and content["note.txt"].decode().strip() == "Grüße"
    assert all("BODY.PEEK[]" not in str(a) for a in asked) and any("PEEK[3]" in str(a) for a in asked)
    assert shelf.saved_content(shelf.entries()[0]) is not None  # remembered


def test_looking_back_goes_on_where_it_stopped(monkeypatch):
    monkeypatch.setattr("gmail_tui.shelf.index.PAGE", 3)
    mail = client(*(letter(n, (f"{n}.txt", "text/plain", b"x")) for n in range(1, 21)))
    shelf = Shelf(mail)
    look(shelf, 6)
    assert names(shelf) == sorted(f"{n}.txt" for n in range(1, 7))
    assert "Looked at 6 of 20 messages, back to" in coverage([shelf])

    for n in (0, -1, -2, -3):  # new mail, more than fits in a page
        mail.inner.mailbox.add(letter(n, (f"new{n}.txt", "text/plain", b"x"), days=0))
    look(shelf, 0)
    assert len(names(shelf)) == 10 and "Looked at 10 of 24" in coverage([shelf])

    # The message it stopped at is gone.
    reach = shelf.reach()[0]
    del mail.inner.mailbox.items[reach.low]
    look(shelf, 3)
    assert {"7.txt", "8.txt", "9.txt"} <= set(names(shelf))
    seen = look(shelf)
    assert seen[-1][0] == seen[-1][1]
    assert set(names(shelf)) >= {f"{n}.txt" for n in range(7, 21)}
    assert coverage([shelf]) == "Looked at all 23 messages"


def test_stopping_keeps_what_was_found(monkeypatch):
    monkeypatch.setattr("gmail_tui.shelf.index.PAGE", 2)
    shelf = Shelf(client(*(letter(n, (f"{n}.txt", "text/plain", b"x")) for n in range(1, 9))))
    stopped = threading.Event()
    shelf.look_back(100, lambda *n: stopped.set(), stopped)
    assert names(shelf) == ["1.txt", "2.txt"] and "Looked at 2 of 8" in coverage([shelf])


def test_nothing_is_claimed_when_nothing_was_seen():
    shelf = Shelf(client(letter(1), letter(2)))
    look(shelf, 0)
    assert coverage([shelf]) == ""
    look(shelf, 1)
    assert "Looked at 1 of 2" in coverage([shelf])
    assert "Not every account" in coverage([shelf, Shelf(client(saving=False))])


def test_a_rebuilt_folder_starts_over():
    mail = client(letter(1, ("a.txt", "text/plain", b"x")))
    shelf = Shelf(mail)
    look(shelf)
    assert names(shelf) == ["a.txt"]
    mail.store.save_found("All Mail", "another", [])
    assert names(shelf) == []


def test_without_saved_mail_the_shelf_is_only_in_memory():
    mail = client(letter(1, ("a.txt", "text/plain", b"x")), saving=False)
    shelf = Shelf(mail)
    look(shelf)
    assert names(shelf) == ["a.txt"] and "all 1" in coverage([shelf])
    assert shelf.content(shelf.entries()[0]).strip() == b"x"
    assert names(Shelf(mail)) == []
    back = shelf.drop(shelf.entries())
    assert names(shelf) == []
    back()
    assert names(shelf) == ["a.txt"]


def test_other_providers_have_every_folder_looked_at():
    mail = client(
        letter(1, ("in.txt", "text/plain", b"x")), letter(2, ("trip.txt", "text/plain", b"x"), home="Travel"),
        letter(3, ("bad.txt", "text/plain", b"x"), home="Spam"), provider="yahoo",
    )
    folders = [f for f in mail.inner.folders() if f.role != "all"]
    mail.inner.folders = lambda: folders
    shelf = Shelf(mail)
    look(shelf)
    assert names(shelf) == ["in.txt", "trip.txt"]


def test_messages_that_leave_take_their_files_along():
    mail = client(letter(1, ("a.txt", "text/plain", b"x")), letter(2, ("b.txt", "text/plain", b"x")))
    shelf = Shelf(mail)
    look(shelf)
    entry = next(e for e in shelf.entries() if e.file.name == "a.txt")
    mail.move(entry.folder.name, [entry.message.uid], "", "trash")
    assert names(shelf) == ["b.txt"]
    with pytest.raises(MailError, match="no longer"):
        shelf.content(entry)


def test_dropped_files_stay_away_until_put_back():
    mail = client(letter(1, ("a.txt", "text/plain", b"x")))
    [message] = mail.list_messages("INBOX", 5)[0]
    mail.read_thread("INBOX", [message.uid], message.thread_key)
    shelf = Shelf(mail)
    shelf.read_saved(GO)
    back = shelf.drop(shelf.entries())
    shelf.read_saved(GO)
    assert names(shelf) == []
    back()
    assert names(shelf) == ["a.txt"]


def test_decoding_survives_damage():
    assert decode(b"aGVs\r\nbG8=", "base64") == b"hello"
    assert decode(b"aGVsbG8", "base64") == b"hel"
    assert decode(b"caf=C3=A9", "quoted-printable").decode() == "café"


# --- kinds, copies, order ---


def test_kinds():
    def kind(name, content_type="application/octet-stream"):
        return File(name, content_type, 1, 1, "1").kind

    assert kind("a.JPG") == kind("photo", "image/png") == PICTURES
    assert kind("a.docx") == DOCUMENTS and kind("a.xlsx") == SHEETS and kind("a.tgz") == ARCHIVES
    assert kind("invite", "text/calendar") == CALENDAR
    assert kind("thing") == kind("invoice.pdf.exe", "application/pdf") == OTHER


def test_identical_files_are_one_pile():
    shelf = Shelf(client(
        letter(1, ("a.txt", "text/plain", b"same")), letter(2, ("a.txt", "text/plain", b"same")),
        letter(3, ("a.txt", "text/plain", b"longer text")), letter(4, ("b.txt", "text/plain", b"same")),
    ))
    look(shelf)
    entries = shelf.entries()
    piles = pile_up(entries)
    assert sorted(len(p.entries) for p in piles) == [1, 1, 2]
    double = next(p for p in piles if len(p.entries) == 2)
    assert not double.certain and double.top.message.subject == "Letter 1"
    assert len(pile_up(entries, group=False)) == 4

    # Knowing the contents finds copies under other names, and tells lookalikes apart.
    for entry in entries:
        entry.file = replace(entry.file, digest=f"{entry.file.encoded}")
    double.entries[1].file = replace(double.entries[1].file, digest="different")
    piles = pile_up(entries)
    assert sorted(sorted(e.message.subject for e in p.entries) for p in piles) == [
        ["Letter 1", "Letter 4"], ["Letter 2"], ["Letter 3"],
    ]
    assert arrange(piles, "biggest")[0].size >= arrange(piles, "biggest")[-1].size
    assert arrange(piles, "newest")[0].top.message.subject == "Letter 1"


# --- content ---


def packed(files):
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return held.getvalue()


@pytest.mark.parametrize("name, data, expected", [
    ("photo.jpg", b"MZ\x90\0\x03" + bytes(50), ["This is a program", "The name says JPG"]),
    ("run.sh", b"#!/bin/sh\necho hi\n", ["This is a script"]),
    ("bill.pdf.js", b"var x = 1", ["This is a program", "made to look like a PDF"]),
    ("photo.jpg", picture(), ["it's a PNG picture"]),
    ("a.docm", packed({"[Content_Types].xml": b""}), ["macros"]),
    ("a.docx", packed({"[Content_Types].xml": b"", "word/vbaProject.bin": b""}), ["macros"]),
    ("a.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "_VBA_PROJECT".encode("utf-16-le"), ["macros"]),
    ("a.zip", packed({"x/setup.exe": b"MZ"}), ["program or a macro file inside: x/setup.exe"]),
    ("page.html", b"<html><body>Sign in</body></html>", ["fake sign-in form"]),
    ("a.pdf", b"%PDF-1.7 /JavaScript", ["contains scripts"]),
    ("disk.iso", bytes(10), ["disk image"]),
])
def test_warnings(name, data, expected):
    found = sniff.warnings(name, data)
    assert len(found) >= len(expected)
    for text in expected:
        assert any(text in line for line in found), found


@pytest.mark.parametrize("name, data", [
    ("a.png", picture()), ("a.csv", b"a,b\n1,2"), ("a.zip", packed({"a.txt": b"x"})), ("a.pdf", b"%PDF-1.4"),
    ("a.docx", packed({"[Content_Types].xml": b""})), ("BMW.txt", b"BM and MZ are letters"), ("a.xyz", b"\0\1\2"),
    ("a.svg", b"<svg xmlns='x'></svg>"), ("notes", b"hi"),
])
def test_ordinary_files_have_no_warnings(name, data):
    assert sniff.warnings(name, data) == []


def test_warnings_before_downloading_go_by_the_name():
    assert "program" in sniff.warnings("a.pdf.exe", None)[0] and sniff.warnings("a.pdf", None) == []


def test_pictures_are_drawn_with_half_blocks():
    shown = preview("a.png", "image/png", picture())
    assert shown.look == "picture" and shown.facts == [("Pixels", "96 × 64")]
    lines = pictures.draw(shown.picture, 48, 40).plain.split("\n")
    assert len(lines) == 16 and {len(line) for line in lines} == {48} and set(lines[0]) == {"▀"}
    assert len(pictures.draw(shown.picture, 200, 10).plain.split("\n")) == 10
    tiny = io.BytesIO()
    Image.new("RGBA", (1, 1), (255, 0, 0, 0)).save(tiny, "PNG")
    text = pictures.draw(pictures.read(tiny.getvalue()), 10, 10, "#102030")
    assert text.plain == "▀" and "#102030" in str(text.spans[0].style)


def test_turned_photos_are_upright():
    held = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (400, 200)).save(held, "JPEG", exif=exif)
    shown = pictures.read(held.getvalue())
    assert (shown.width, shown.height) == (200, 400) and shown.small.height > shown.small.width


def test_picture_bombs_are_refused_without_unpacking():
    import struct
    import zlib

    head = struct.pack(">IIBBBBB", 60000, 60000, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", 13) + b"IHDR" + head + struct.pack(">I", zlib.crc32(b"IHDR" + head))
    shown = preview("a.png", "image/png", b"\x89PNG\r\n\x1a\n" + chunk + b"\0\0\0\0IDAT" + bytes(4))
    assert shown.look == "facts" and "to show here" in shown.note
    damaged = preview("a.png", "image/png", picture()[:60])
    assert damaged.look == "facts" and "damaged" in damaged.note


def test_text_is_cleaned_and_cut():
    shown = preview("a.txt", "text/plain", b"one\x1b[2Jtwo\n" * (MAX_LINES + 5))
    assert shown.look == "text" and "\x1b" not in shown.text and "one[2Jtwo" in shown.text
    assert shown.text.count("\n") == MAX_LINES - 1 and "Only the start" in shown.note
    assert preview("a.txt", "text/plain", "é".encode("utf-16")).text == "é"
    assert preview("a.txt", "text/plain", b"caf\xe9").text == "café"
    assert preview("a.txt", "text/plain", b"").note == "The file is empty."
    assert preview("a.md", "text/plain", b"# Hi").look == "markdown"


def test_tables():
    shown = preview("a.csv", "text/csv", b'name;n\n"a;b";1\nshort\n')
    assert shown.look == "table" and shown.rows == [["name", "n"], ["a;b", "1"], ["short", ""]]
    many = preview("a.csv", "text/csv", b"a,b\n" + b"1,2\n" * 1000)
    assert len(many.rows) == 201 and "first 200 rows" in many.note
    assert preview("a.csv", "text/csv", b"just words\n").look == "text"


def test_archives_are_listed_not_unpacked(monkeypatch):
    data = packed({"../../etc/x\x1b.txt": b"x", "big.bin": bytes(150 * 1024 * 1024)})
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *a, **k: pytest.fail("unpacked"))
    shown = preview("a.zip", "application/zip", data)
    assert [r[0] for r in shown.rows] == ["../../etc/x.txt", "big.bin"]
    assert shown.facts[0][1].startswith("2 files, 150 MB") and any("suspiciously" in w for w in shown.warnings)
    end = data.rfind(b"PK\x05\x06")
    huge = data[:end + 12] + b"\xff\xff\xff\x7f" + data[end + 16:]
    assert "too long to show" in preview("a.zip", "application/zip", huge).note


def test_calendars_and_messages():
    event = "BEGIN:VEVENT\r\nUID:{0}\r\nDTSTART:20300105T100000Z\r\nSUMMARY:Lunch {0}\r\nLOCATION:Here\r\nEND:VEVENT\r\n"
    data = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{event.format(1)}{event.format(2)}END:VCALENDAR\r\n".encode()
    shown = preview("a.ics", "text/calendar", data)
    assert shown.look == "events" and len(shown.rows) == 2 and "Lunch 1" in shown.rows[0][0]
    assert "at Here" in shown.rows[0]
    assert preview("a.ics", "text/calendar", b"BEGIN:VCALENDAR\nnonsense").look == "facts"
    mail = preview("a.eml", "message/rfc822", b"From: Ann <ann@example.org>\nSubject: Old\n\nThe text\n")
    assert mail.look == "text" and mail.text.strip() == "The text" and ("Subject", "Old") in mail.facts
    page = preview("a.html", "text/html", b"<html><script>evil()</script><p>Hello</p></html>")
    assert "Hello" in page.text and "evil" not in page.text


def test_random_bytes_never_break_a_preview():
    import random

    rng = random.Random(3)
    starts = [b"", *(magic for magic, _ in sniff.MAGIC), b"RIFF1234WEBP", b"BEGIN:VCALENDAR\r\n", b"<html>"]
    for start in starts:
        for name in ("a.png", "a.csv", "a.md", "a.ics", "a.eml", "a.zip"):
            preview(name, "application/octet-stream", start + rng.randbytes(300))
