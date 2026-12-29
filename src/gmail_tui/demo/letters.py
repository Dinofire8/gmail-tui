"""The mail in the demo. Everyone and everything in it is invented."""

import random
import struct
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime

ME = "Robin Vale <robin@example.com>"
SIDE = "Robin Vale <robin@example.org>"

JUNE = "June Abara <june@example.org>"
OTIS = "Otis Finch <otis@example.net>"
MUM = "Mum <marigold.vale@example.org>"
PRIYA = "Priya Raman <priya@work.example.com>"
TOMASZ = "Tomasz Wilk <tomasz@work.example.com>"
LANDLORD = "Mr. Pemberton <pemberton@lettings.example.net>"
COUNCIL = "Duck Pond Committee <pond@town.example.org>"


@dataclass
class Letter:
    sender: str
    subject: str
    body: str
    when: datetime
    to: str = ME
    home: str = "INBOX"  # the folder it's in; "" is archived
    talk: str = ""  # letters with the same one are a conversation
    unread: bool = False
    starred: bool = False
    html: str = ""
    files: list[tuple[str, str, bytes]] = field(default_factory=list)
    invite: str = ""
    headers: dict[str, str] = field(default_factory=dict)


# --- attachments ---


def picture(width: int = 96, height: int = 64) -> bytes:
    """A small PNG of a sunset over a pond."""
    rows = b""
    for y in range(height):
        rows += b"\0"
        for x in range(width):
            sun = (x - 60) ** 2 + (y - 26) ** 2 < 120
            pond = y > 42
            wave = pond and (x + y * 5) % 17 < 3
            rows += bytes(
                (255, 226, 130) if sun else (120, 150, 190) if wave else (40, 70, 110) if pond
                else (250 - y, 130 + y, 110 + y * 2)
            )

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def pdf(line: str) -> bytes:
    """A one-page PDF with a single line on it."""
    text = f"BT /F1 20 Tf 60 760 Td ({line}) Tj ET".encode()
    parts = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, places = b"%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, part)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    return out + (
        b"xref\n0 6\n0000000000 65535 f \n%strailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (table, len(out))
    )


def invitation(uid: str, title: str, start: datetime, hours: float, place: str, host: str) -> str:
    name, _, address = host.rstrip(">").partition(" <")

    def stamp(moment: datetime) -> str:
        return f"{moment.astimezone(UTC):%Y%m%dT%H%M%SZ}"

    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//gmail-tui//demo//EN", "METHOD:REQUEST",
        "BEGIN:VEVENT", f"UID:{uid}@demo.example.com", f"DTSTAMP:{stamp(datetime.now())}",
        f"DTSTART:{stamp(start)}", f"DTEND:{stamp(start + timedelta(hours=hours))}",
        f"SUMMARY:{title}", f"LOCATION:{place}", f"ORGANIZER;CN={name}:mailto:{address}",
        "ATTENDEE;CN=Robin Vale;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:robin@example.com",
        f"ATTENDEE;CN={name};PARTSTAT=ACCEPTED:mailto:{address}",
        "END:VEVENT", "END:VCALENDAR", "",
    ])


# --- the mail ---


def newsletter(title: str, intro: str, items: list[tuple[str, str]], site: str) -> str:
    rows = "".join(
        f'<h3><a href="https://{site}/{index}">{head}</a></h3><p>{text}</p>'
        for index, (head, text) in enumerate(items, 1)
    )
    return (
        f"<html><body><h1>{title}</h1><p>{intro}</p>{rows}<hr>"
        f'<p>You get this because you signed up at 2 in the morning. '
        f'<a href="https://{site}/unsubscribe">Unsubscribe</a></p></body></html>'
    )


def bulk(address: str) -> dict[str, str]:
    return {
        "List-Unsubscribe": f"<mailto:unsubscribe@{address.rpartition('@')[2]}?subject=unsubscribe>",
        "Precedence": "bulk",
    }


def current(now: datetime) -> list[Letter]:
    """The last few weeks, written by hand."""

    def ago(days: float = 0, hours: float = 0, minutes: float = 0) -> datetime:
        return now - timedelta(days=days, hours=hours, minutes=minutes)

    def at(days: int, hour: int, minute: int = 0) -> datetime:
        return (now - timedelta(days=days)).replace(hour=hour, minute=minute, second=0)

    friday = (now + timedelta(days=(4 - now.weekday()) % 7 or 7)).replace(hour=19, minute=0, second=0, microsecond=0)
    return [
        Letter(
            "Parcel Pigeon <no-reply@pigeon.example.com>", "Your sign-in code is 481 920",
            "Hello Robin,\n\nYour sign-in code is 481 920. It works for 10 minutes.\n\n"
            "If you didn't ask for this, someone may be very interested in your parcels.\n\n"
            "Parcel Pigeon. We get there eventually.",
            ago(minutes=4), unread=True, headers={"Auto-Submitted": "auto-generated"},
        ),
        Letter(
            JUNE, "The goose is back",
            "He's back.\n\nSame goose. Same look. He is standing in front of number 14 like he pays rent there, "
            "and the postman has started leaving the letters with me.\n\nDo we have a plan?\n\nJune",
            ago(hours=5), talk="goose",
        ),
        Letter(
            ME, "Re: The goose is back",
            "I have half a baguette and no dignity. Give me ten minutes.\n\nRobin",
            ago(hours=4, minutes=40), to=JUNE, home="Sent", talk="goose",
        ),
        Letter(
            OTIS, "Re: The goose is back",
            "Do NOT give him bread. That's how it started last year.\n\nI looked it up. You have to appear large "
            "and unbothered. I've been practising in the hallway.\n\nOtis",
            ago(hours=2, minutes=10), to=f"{ME}, {JUNE}", talk="goose", unread=True,
        ),
        Letter(
            JUNE, "Re: The goose is back",
            "Update: Otis appeared large. The goose appeared larger.\n\nOtis is fine. His umbrella isn't. "
            "Photo attached, taken from indoors for reasons.\n\nJune",
            ago(minutes=22), to=f"{ME}, {OTIS}", talk="goose", unread=True, starred=True,
            files=[("goose-at-sunset.png", "image/png", picture())],
        ),
        Letter(
            PRIYA, "Quarterly numbers, now with fewer mistakes",
            "Hi Robin,\n\nThe fixed numbers are attached. The first version said we sold 40,000 lamps in March. "
            "It was 40, and one of them came back.\n\nCould you check the summary by Thursday? "
            "Tomasz wants to put it on a slide, and you know what happens to numbers on slides.\n\nThanks!\nPriya",
            ago(hours=3), unread=True, talk="numbers",
            files=[
                ("lamps-q3.csv", "text/csv", b"month,sold,returned\nJuly,212,3\nAugust,187,1\nSeptember,240,0\n"),
                ("summary.pdf", "application/pdf", pdf("Lamps: going well, considering.")),
            ],
        ),
        Letter(
            f"{TOMASZ}", "Invitation: Lamp naming workshop",
            "We need names for the new lamps. \"Lamp 7\" isn't testing well.\n\n"
            "Bring three ideas. No puns on \"light\", please. Legal has a list.\n\nTomasz",
            ago(hours=6), unread=True,
            invite=invitation(
                "lamps", "Lamp naming workshop", (now + timedelta(days=1)).replace(hour=14, minute=0, second=0),
                1, "Room Edison", TOMASZ,
            ),
        ),
        Letter(
            MUM, "Fwd: Fwd: Fwd: 12 uses for old jars",
            "Thought of you!!\n\nNumber 9 is clever. Number 11 I would not do indoors.\n\n"
            "Are you eating? Dad says hello. He has bought another drill.\n\nLove, Mum xx\n\n"
            "P.S. How do I turn off the big letters on the tablet",
            ago(hours=9), unread=True,
        ),
        Letter(
            "Third Bank of Example <security@third-bank-example.example.net>",
            "URGENT: Your acount will be closed in 24 hours!!",
            "",
            ago(hours=11), unread=True,
            headers={"Reply-To": "third.bank.helpdesk@example.org"},
            html=(
                "<html><body><p>Dear Valued Costumer,</p><p>We have detect unusual activity on your acount. "
                "To avoid the closing, you must confirm your password and card number <b>within 24 hours</b>.</p>"
                '<p><a href="http://third-bank-example.example.net/verify?id=robin">https://bank.example.com/login</a></p>'
                "<p>Do not tell anybody about this email, including the bank.</p>"
                "<p>Sincerely,<br>The Department of Security</p></body></html>"
            ),
        ),
        Letter(
            LANDLORD, "Re: The noise from the ceiling",
            "Dear tenant,\n\nI have looked into the noise. It's the pipes. The pipes have always sung. "
            "The previous tenant called it charming, in writing.\n\nA man will come on Tuesday between 8 and 18. "
            "He will not call ahead.\n\nRegards,\nA. Pemberton",
            at(1, 16, 12), talk="noise",
        ),
        Letter(
            ME, "The noise from the ceiling",
            "Dear Mr. Pemberton,\n\nThe ceiling has started humming at night. It's in tune, which makes it worse. "
            "Could someone have a look?\n\nBest,\nRobin Vale",
            at(3, 8, 40), to=LANDLORD, home="Sent", talk="noise",
        ),
        Letter(
            "Paper Airlines <bookings@paperair.example.com>", "Your booking is confirmed: PX 204 to Lisbon",
            "Thank you for flying Paper Airlines.\n\nPX 204, seat 14F (window, we think)\n"
            "Departs 09:25, arrives 11:40\nHand luggage: one bag, folded neatly\n\n"
            "Your boarding pass is attached. Please don't crease it.",
            at(1, 11, 5), home="Travel", starred=True,
            files=[("boarding-pass.pdf", "application/pdf", pdf("PX 204  LISBON  SEAT 14F"))],
        ),
        Letter(
            JUNE, "Invitation: Soup night",
            "It's my turn. The theme is \"orange\". I will not be taking questions.\n\n"
            "Bring a bowl, because I own three.\n\nJune",
            at(1, 9, 30), unread=True,
            invite=invitation("soup", "Soup night at June's", friday, 3, "June's kitchen", JUNE),
        ),
        Letter(
            COUNCIL, "Minutes of the Duck Pond Committee",
            "Present: 6 members, 11 ducks.\n\n1. The ducks were counted. The result is disputed.\n"
            "2. The proposal to rename the pond \"Lake\" was rejected, 4 to 2.\n"
            "3. Goose: see separate document. The separate document has been eaten.\n"
            "4. Any other business: there was too much of it.\n\nThe next meeting is outdoors unless it's nice.",
            at(2, 18, 20), headers=bulk("pond@town.example.org") | {"List-Id": "<pond.town.example.org>"},
        ),
        Letter(
            "The Slow Loaf <hello@slowloaf.example.com>", "Issue 88: Your starter misses you", "",
            at(2, 7, 0), unread=True, headers=bulk("hello@slowloaf.example.com"),
            html=newsletter("The Slow Loaf", "A weekly letter about bread, patience and flour in the keyboard.", [
                ("Is it alive?", "Seven signs that your starter is thriving, and two that it's a new life form."),
                ("Reader question", "\"Can I freeze it?\" You can. It will remember."),
                ("Recipe: Tuesday rye", "Takes until Thursday."),
            ], "slowloaf.example.com"),
        ),
        Letter(
            "Toastmaster 3000 <device@home.example.net>", "Your toaster has finished updating",
            "Toaster firmware 9.4.1 is installed.\n\nWhat's new:\n• Bread detection is up to 12% less judgmental\n"
            "• Fixed: the toaster no longer joins video calls\n• Privacy: crumbs are now processed locally\n\n"
            "Please don't switch off your toaster while it's thinking.",
            at(2, 3, 14), headers={"Auto-Submitted": "auto-generated"},
        ),
        Letter(
            TOMASZ, "Lunch?",
            "The new place by the station does dumplings. They also do dumplings filled with smaller dumplings.\n\n"
            "Wednesday?\n\nT.",
            at(3, 10, 15), talk="lunch",
        ),
        Letter(ME, "Re: Lunch?", "Wednesday. I'll bring a small fork.\n\nRobin", at(3, 10, 31), to=TOMASZ, home="Sent", talk="lunch"),
        Letter(TOMASZ, "Re: Lunch?", "I like how you think.", at(3, 10, 33), talk="lunch"),
        Letter(
            "Example City Library <desk@library.example.org>", "Overdue: \"How to Stop Putting Things Off\"",
            "Dear Robin Vale,\n\nThis book was due 412 days ago:\n\n    How to Stop Putting Things Off\n\n"
            "The fine is 41.20. We'd rather have the book. There is a waiting list, though nobody on it is in a hurry.\n\n"
            "Your library",
            at(4, 9, 0), starred=True,
        ),
        Letter(
            "Cloudy Storage <billing@cloudy.example.com>", "Your receipt for October",
            "Plan: Slightly More Than You Need, 200 GB\nPaid: 2.99\nUsed: 3 GB, of which 2.8 GB are one video\n\n"
            "Thanks for being with us.",
            at(5, 6, 30), home="Receipts",
            files=[("receipt-1024.pdf", "application/pdf", pdf("Receipt 1024: 2.99"))],
        ),
        Letter(
            OTIS, "Chess, move 14",
            "Knight to f5.\n\nI thought about this one for eleven days, so please don't answer in four seconds "
            "like last time.\n\nOtis",
            at(6, 21, 45), talk="chess",
        ),
        Letter(ME, "Re: Chess, move 14", "Queen takes f5.\n\nSorry.", at(6, 21, 46), to=OTIS, home="Sent", talk="chess"),
        Letter(
            PRIYA, "Does anyone know whose plant this is",
            "There's a cactus in the meeting room with a visitor badge. It says \"Gary\".\n\n"
            "Facilities doesn't have a Gary. The badge is valid until 2031.\n\nPriya",
            at(8, 13, 20), to=f"{ME}, {TOMASZ}",
        ),
        Letter(
            "Dr. Prince N. Heritance <prince@fortune.example.net>", "Confidential: 14,000,000 awaits you",
            "Dearest friend,\n\nI'm a prince with a problem, and the problem is money. I have too much of it.\n\n"
            "Send only 200 for the paperwork, and half is yours. Also your full name, passport and favourite colour.\n\n"
            "Yours in haste,\nThe Prince",
            at(2, 4, 44), home="Spam", unread=True,
        ),
        Letter(
            "MEGA DEALS <winner@deals.example.net>", "🎉 You are visitor number 1,000,000 (again)",
            "Congratulations!!! You've won a phone, or a photo of a phone.\n\nClick here: http://deals.example.net/claim",
            at(3, 2, 2), home="Spam", unread=True, headers=bulk("winner@deals.example.net"),
        ),
    ]


LISTS = [  # sender, every how many days, how often it's opened, subjects
    ("Lamp Weekly <news@lampweekly.example.com>", 7, 0.7, [
        "Ten lamps to watch", "Is the floor lamp over?", "An interview with a dimmer", "Bulbs: a retrospective",
    ]),
    ("Daily Deals <deals@shop.example.com>", 2, 0.03, [
        "Today only, like yesterday", "Socks: now in pairs", "Your basket is lonely", "Last chance (not really)",
        "A discount on things you don't need",
    ]),
    ("GymBuddy <coach@gym.example.net>", 4, 0.0, [
        "We noticed you haven't been", "The treadmill asked about you", "It's leg day somewhere", "Still here, Robin",
    ]),
    ("Stack of Books <club@books.example.org>", 14, 0.9, [
        "This month: a very long one", "Nobody finished it, let's meet anyway", "Vote for the next book",
    ]),
    ("Build Bot <ci@work.example.com>", 5, 0.4, [
        "Build passed", "Build failed: missing semicolon", "Build passed, suspiciously quickly", "Build is thinking",
    ]),
]
FRIENDS = [  # who, every how many days, subjects, what they say
    (JUNE, 9, ["Balcony tomatoes", "That noise again", "Movie on Sunday?", "Borrowing your ladder", "Cake emergency"],
     "Tell me you're free.\n\nJune"),
    (OTIS, 13, ["Chess, next move", "Found your umbrella", "A theory about pigeons", "Pub quiz: we need a history person"],
     "No hurry. Well, some hurry.\n\nOtis"),
    (MUM, 11, ["How do I print", "Look at this dog", "Your cousin's news", "Did you get my last email"],
     "Call when you can. Nothing's wrong!!\n\nLove, Mum xx"),
    (PRIYA, 6, ["Notes from today", "Quick question", "Slides, version 9", "The printer is back"],
     "Could you take a look when you have a moment?\n\nPriya"),
    (TOMASZ, 10, ["Lunch?", "Idea, probably bad", "Who moved the whiteboard", "Budget, sadly"],
     "Let me know what you think.\n\nT."),
    ("Ingrid Solberg <ingrid@example.net>", 21, ["Greetings from the lighthouse", "Fog report", "A seal update"],
     "It's very quiet here. The seal says hi.\n\nIngrid"),
]
REPLIES = ["Yes!", "Sounds good to me.", "Give me until tomorrow.", "Ha. Absolutely.", "I'll be there.", "Let me check."]


def history(now: datetime) -> list[Letter]:
    """The rest of the year, put together from the lists above. The same every time."""
    rng = random.Random(7)
    letters = []
    for sender, every, opened, subjects in LISTS:
        day = rng.randint(1, every)
        while day < 365:
            letters.append(Letter(
                sender, rng.choice(subjects), "Read this in your browser, or don't.\n\nWe'll write again either way.",
                _on(now, day, rng.choice([6, 7, 8, 8, 9, 17]), rng), home="INBOX" if day < 40 else "",
                unread=rng.random() > opened, headers=bulk(sender.rstrip(">").partition("<")[2]),
            ))
            day += rng.randint(max(1, every - 1), every + 1)
    for friend, every, subjects, text in FRIENDS:
        day = rng.randint(7, 7 + every)
        while day < 365:
            subject = rng.choice(subjects)
            when = _on(now, day, rng.choice([9, 10, 12, 13, 16, 18, 20, 21]), rng)
            talk = f"{friend}-{day}"
            letters.append(Letter(friend, subject, text, when, home="INBOX" if day < 25 else "", talk=talk))
            if rng.random() < 0.8:
                letters.append(Letter(
                    ME, f"Re: {subject}", f"{rng.choice(REPLIES)}\n\nRobin",
                    when + timedelta(minutes=rng.choice([4, 11, 35, 90, 240, 900])), to=friend, home="Sent", talk=talk,
                ))
            day += rng.randint(max(1, every // 2), every + every // 2)
    return letters


def _on(now: datetime, day: int, hour: int, rng: random.Random) -> datetime:
    return (now - timedelta(days=day)).replace(hour=hour, minute=rng.randrange(60), second=rng.randrange(60))


def side_job(now: datetime) -> list[Letter]:
    """The second account, which is quieter."""
    return [
        Letter(
            "Bettina Krol <bettina@example.net>", "Commission: one portrait, one llama",
            "Hello!\n\nI saw your watercolours at the market. Do you paint llamas? Mine is called Kevin, "
            "and he can hold still for up to four minutes.\n\nBettina",
            now - timedelta(hours=7), to=SIDE, unread=True,
        ),
        Letter(
            "Market Office <stalls@market.example.com>", "Stall 22 is yours for spring",
            "Dear Robin,\n\nStall 22 is confirmed. It's between the honey man and the other honey man. "
            "Please don't take sides.\n\nThe Market Office",
            now - timedelta(days=3), to=SIDE, starred=True,
        ),
    ]


def arrivals() -> list[tuple[int, Letter]]:
    """Mail that comes in while the demo is open: seconds after the start, and what."""
    now = datetime.now()
    return [
        (45, Letter(
            OTIS, "Re: The goose is back",
            "New development. He has brought a friend.\n\nOtis", now, to=f"{ME}, {JUNE}", talk="goose", unread=True,
        )),
        (150, Letter(
            "Parcel Pigeon <no-reply@pigeon.example.com>", "Your parcel is nearly there",
            "Your parcel is 3 stops away. It has been 3 stops away since noon.\n\nThank you for your patience.",
            now, unread=True, headers={"Auto-Submitted": "auto-generated"},
        )),
        (300, Letter(
            MUM, "I found the button", "THE LETTERS ARE NORMAL NOW\n\nLove, Mum xx", now, unread=True,
        )),
    ]


def answer(message: EmailMessage, now: datetime) -> Letter:
    """What comes back when something is sent from the demo."""
    subject = str(message["Subject"] or "")
    return Letter(
        str(message["To"]).split(",")[0], subject if subject.lower().startswith("re:") else f"Re: {subject}",
        "Thanks for your message! It never left your computer, because this is a demo, but I enjoyed it.\n\n"
        "A real person would have taken longer to answer.",
        now, to=str(message["From"]), unread=True, headers={"Auto-Submitted": "auto-replied"},
    )


def build(letter: Letter, ident: str, first: str) -> bytes:
    """The letter as it would come from a server."""
    simple = not (letter.html or letter.invite or letter.files)
    if simple and (letter.subject + letter.body).isascii():  # EmailMessage is slow for a whole year
        head = {
            "From": letter.sender, "To": letter.to, "Subject": letter.subject,
            "Date": format_datetime(letter.when.astimezone()), "Message-ID": ident,
        }
        if first != ident:
            head |= {"In-Reply-To": first, "References": first}
        lines = "".join(f"{name}: {value}\n" for name, value in (head | letter.headers).items())
        return f"{lines}Content-Type: text/plain; charset=utf-8\n\n{letter.body}\n".encode()
    message = EmailMessage()
    message["From"] = letter.sender
    message["To"] = letter.to
    message["Subject"] = letter.subject
    message["Date"] = format_datetime(letter.when.astimezone())
    message["Message-ID"] = ident
    if first != ident:
        message["In-Reply-To"] = message["References"] = first
    for name, value in letter.headers.items():
        message[name] = value
    if letter.body:
        message.set_content(letter.body)
    if letter.html:
        if letter.body:
            message.add_alternative(letter.html, subtype="html")
        else:
            message.set_content(letter.html, subtype="html")
    if letter.invite:
        message.add_alternative(letter.invite, subtype="calendar", params={"method": "REQUEST"})
    for name, kind, data in letter.files:
        maintype, _, subtype = kind.partition("/")
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return message.as_bytes()
