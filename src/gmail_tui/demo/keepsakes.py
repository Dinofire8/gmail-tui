"""Letters with files in them, so the shelf has something to show. All invented."""

import io
import zipfile
from datetime import datetime, timedelta

from PIL import Image

from gmail_tui.demo.letters import COUNCIL, JUNE, LANDLORD, ME, MUM, PRIYA, TOMASZ, Letter, invitation, pdf, picture

MINUTES = """\
# Duck Pond Committee

**Present:** everyone, and a goose.

1. The bench is still damp.
2. *Motion to name the goose:* tied, 4 to 4. The goose abstained.
3. Bread is now a **controlled substance**.

| Bird    | Count | Mood      |
| ------- | ----: | --------- |
| Ducks   |    14 | Content   |
| Goose   |     1 | Otherwise |

> Next meeting: outdoors, unless it's nice.
"""
BUDGET = """\
item,quantity,price,total,note
Bread (confiscated),12,0.00,0.00,evidence
Umbrella,1,18.50,18.50,for Otis
"Sign, politely worded",2,24.00,48.00,ignored so far
Bench varnish,3,9.75,29.25,still damp
"""


def archive(files: dict[str, bytes]) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in files.items():
            target.writestr(name, data)
    return held.getvalue()


def photo(width: int, height: int) -> bytes:
    """The sunset again, as a JPEG of any size."""
    held = io.BytesIO()
    Image.open(io.BytesIO(picture())).resize((width, height)).save(held, "JPEG", quality=92)
    return held.getvalue()


def keepsakes(now: datetime) -> list[Letter]:
    def ago(days: int, hour: int) -> datetime:
        return (now - timedelta(days=days)).replace(hour=hour, minute=12, second=0)

    sunset = picture()
    meeting = invitation("pond", "Duck Pond Committee", now + timedelta(days=5), 2, "Outdoors", COUNCIL)
    return [
        Letter(
            COUNCIL, "Minutes and the budget", "Dear all,\n\nAttached, as nobody requested.\n\nThe Committee",
            ago(9, 10), files=[
                ("minutes.md", "text/markdown", MINUTES.encode()), ("budget.csv", "text/csv", BUDGET.encode()),
                ("next-meeting.ics", "text/calendar", meeting.encode()),
            ],
        ),
        Letter(
            MUM, "THE PICTURE JUNE SENT ME", "LOOK AT THIS GOOSE\n\nLove, Mum xx", ago(16, 19), home="",
            files=[("goose-at-sunset.png", "image/png", sunset)],
        ),
        Letter(
            JUNE, "Everything from the picnic", "All of them, including the ones with thumbs.\n\nJune",
            ago(44, 20), home="", files=[("picnic.zip", "application/zip", archive({
                "picnic/pond.jpg": photo(1200, 800), "picnic/thumb.jpg": photo(640, 640),
                "picnic/thumb again.jpg": photo(640, 480), "picnic/read me first.txt": b"Bring bread. Do not bring bread.\n",
            }))],
        ),
        Letter(
            "Accounts Departmant <billing@invoices.example.net>", "Your invoice is overdue",
            "Dear customer,\n\nPlease see the invoice.\n\nAccounts", ago(61, 3), home="",
            files=[("invoice.pdf.exe", "application/pdf", b"MZ" + bytes(range(256)) * 40)],
        ),
        Letter(
            TOMASZ, "The slide", "One slide. I promise.\n\nTomasz", ago(75, 15), home="",
            files=[("lamps, the slide.pdf", "application/pdf", pdf("Lamps: up. Mostly."))],
        ),
        Letter(
            PRIYA, "Wallpaper for the office screens", "Large enough for every wall we have.\n\nPriya", ago(120, 11),
            home="", files=[("office-wall.jpg", "image/jpeg", photo(2400, 1600))],
        ),
        Letter(
            ME, "The rent, on time", "Dear Mr. Pemberton,\n\nPlease find proof attached.\n\nRobin", ago(29, 9),
            to=LANDLORD, home="Sent", files=[("rent.pdf", "application/pdf", pdf("Paid. In full."))],
        ),
    ]
