"""Invitations in mail, and making events from messages."""

import re
from email.utils import parsedate_to_datetime

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Static, Switch

from gmail_tui.calendar import events, invites, words
from gmail_tui.calendar.book import ALL, ONE
from gmail_tui.calendar.events import DAY, Event, all_day, from_component
from gmail_tui.calendar.invites import Invite
from gmail_tui.calendar.quickadd import find_when
from gmail_tui.models import Email
from gmail_tui.tui.screens.calendar import CalendarScreen, Ribbon
from gmail_tui.tui.screens.event import MEETING, EventForm, blank, clash_text, clashes, meeting_link
from gmail_tui.tui.tasks import in_thread

BUTTONS = {"accept": "ACCEPTED", "maybe": "TENTATIVE", "decline": "DECLINED"}
SAID = {"ACCEPTED": "accepted", "TENTATIVE": "said maybe to", "DECLINED": "declined"}
KINDS = {"REQUEST": "Invitation", "CANCEL": "Cancelled", "REPLY": "Answer", "PUBLISH": "Event"}


def banner(email: Email) -> Text:
    """A line for the top of a message that has an invitation."""
    invite = invites.find([email])
    if invite is None:
        return Text()
    event = invite.event
    text = Text().append(f"📅 {KINDS.get(invite.method, 'Event')}: ", "bold")
    text.append(f"{event.title} · {words.when(event.start, event.end, events.now().date())}")
    text.append("  press I to answer\n" if invite.method == "REQUEST" else "  press I for details\n", "italic")
    return text


class InviteCard(ModalScreen[None]):
    BINDINGS = [("escape", "dismiss(None)", "Close")]

    def __init__(self, invite: Invite, sender: str, client) -> None:
        super().__init__()
        self.invite = invite
        self.sender = sender
        self.client = client
        self.account = client.account
        self.book = self.app.calendar_watch.book
        self.working = False
        self.day = events.localize(invite.event.start)
        if not all_day(self.day):
            self.day = self.day.date()

    @property
    def _can_reply(self) -> bool:
        organizer = self.invite.organizer
        return (
            self.invite.method == "REQUEST" and organizer is not None
            and not invites.is_mine(self.invite, self.account.email)
        )

    def compose(self) -> ComposeResult:
        invite = self.invite
        with Vertical(classes="dialog", id="invite"):
            with VerticalScroll(id="invite-about", can_focus=False):
                yield Static(self._about(), markup=False)
            yield Ribbon(id="invite-ribbon", markup=False)
            yield Static(id="invite-status", markup=False)
            if self._can_reply:
                with Horizontal(classes="field", id="invite-tell"):
                    # Someone not on the guest list has less reason to write to the organizer.
                    yield Switch(invites.me(invite, self.account.email) is not None, id="tell")
                    yield Label(f"Email my answer to {invite.organizer.address}", markup=False)
            with Horizontal(classes="buttons", id="invite-buttons"):
                if invite.method == "REQUEST":
                    yield Button("Accept", id="accept", variant="success")
                    yield Button("Maybe", id="maybe", variant="primary")
                    yield Button("Decline", id="decline", variant="error")
                elif invite.method == "CANCEL":
                    yield Button("Remove from calendar", id="remove", variant="error", disabled=True)
                elif invite.method != "REPLY":
                    yield Button("Add to calendar", id="add", variant="primary")
                yield Button("Close", id="close")

    def _about(self) -> Text:
        invite, now = self.invite, events.now()
        event = invite.event
        if invite.method == "CANCEL":
            text = Text().append("This event was cancelled\n", "bold")
        elif invite.method == "REPLY" and invite.attendees:
            person = invite.attendees[0]
            text = Text().append(f"{person.name or person.address} {SAID.get(person.status, 'answered')} your invitation\n", "bold")
        else:
            text = Text()
        text.append(f"{words.titled(event.title)}\n", "bold")
        text.append(words.when(event.start, event.end, now.date()))
        text.append(f" · {words.distance(event.start, now)}\n", "dim")
        if event.rrule:
            text.append(f"↻ {words.repeats(event.rrule, now.date())}\n")
        elif invite.one_of_series:
            text.append("One occurrence of a repeating event\n", "dim")
        if event.location:
            text.append(f"at {event.location}\n")
        if invite.organizer:
            text.append("Organizer: ", "dim").append(f"{invite.organizer.label}\n")
        if len(invite.attendees) > 1:
            going = sum(p.status == "ACCEPTED" for p in invite.attendees)
            text.append("Guests: ", "dim").append(f"{len(invite.attendees)} invited, {going} going\n")
        text.append("Email from: ", "dim").append(self.sender)
        return text

    def on_mount(self) -> None:
        self._look_up()

    @work(exclusive=True)
    async def _look_up(self) -> None:
        """Compare with what's already in the calendar."""
        invite, notes = self.invite, []
        ribbon = self.query_one(Ribbon)
        ribbon.display = False
        try:
            stored = await in_thread(self.book.components, invite.event.uid)
            items = await in_thread(self.book.between, self.day, self.day + DAY)
        except Exception as error:
            self.query_one("#invite-status", Static).update(str(error))
            return
        if invite.method in ("REQUEST", "PUBLISH"):
            ribbon.display = True
            ribbon.show(items, self.day)
            if found := await clashes(self.app, invite.event):
                notes.append(clash_text(found))
            elif not all_day(invite.event.start):
                notes.append("You're free then.")
        if stored:
            if max(map(invites.sequence, stored)) > invite.sequence:
                notes.append("This is outdated: your calendar has a newer version.")
            status = str(stored[0].get("STATUS", "")).upper()
            if invite.method == "REQUEST":
                notes.append("In your calendar as maybe." if status == "TENTATIVE" else "Already in your calendar.")
        if invite.method == "CANCEL":
            self.query_one("#remove", Button).disabled = not stored
            if not stored:
                notes.append("It isn't in your calendar, so there's nothing to do.")
        if events.instant(invite.event.end) < events.instant(events.now()) and not invite.event.rrule:
            notes.append("This has already ended.")
        self.query_one("#invite-status", Static).update("\n".join(notes))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        choice = event.button.id
        if choice == "close":
            self.dismiss(None)
        elif not self.working:
            self.working = True
            self.query_one("#invite-buttons").disabled = True
            self._act(choice)

    @work
    async def _act(self, choice: str) -> None:
        app = self.app
        app.pending += 1
        try:
            done = await self._answer(BUTTONS[choice]) if choice in BUTTONS else await self._store(choice)
        except Exception as error:
            self.notify(str(error) or type(error).__name__, severity="error", timeout=10, markup=False)
            self.working = False
            self.query_one("#invite-buttons").disabled = False
            self.query_one(f"#{choice}").focus()
            return
        finally:
            app.pending -= 1
        app.notify(done, markup=False)
        app.calendar_watch.tick()
        self.dismiss(None)

    async def _answer(self, answer: str) -> str:
        """Tell the organizer first, so a failure leaves nothing half done."""
        told = self._can_reply and self.query_one("#tell", Switch).value
        done = {"ACCEPTED": "Accepted", "TENTATIVE": "Answered maybe", "DECLINED": "Declined"}[answer]
        if told:
            message = invites.reply(self.invite, self.account, answer)
            warning = await in_thread(self.client.send, message)
            self.app.run_worker(self._save_copy(self.app, self.client, message))
            done = warning or f"{done}, and told {self.invite.organizer.address}"
        try:
            if answer == "DECLINED":
                await self._remove()
            else:
                await self._put(invites.answered(self.invite, self.account.email, answer))
        except Exception as error:
            if not told:
                raise
            return f"Your answer was sent, but your calendar wasn't updated: {error}"
        return done

    async def _store(self, choice: str) -> str:
        if choice == "remove":
            await self._remove()
            return "Removed from your calendar"
        await self._put(self.invite.components)
        return "Added to your calendar"

    async def _put(self, components: list) -> None:
        minutes = self.app.cfg["calendar"]["remind_minutes"]
        await in_thread(self.book.put, components, self.invite.zones, minutes)

    async def _remove(self) -> None:
        uid = self.invite.event.uid
        if not await in_thread(self.book.components, uid):
            return
        if self.invite.one_of_series:
            original = self.invite.components[0]["RECURRENCE-ID"].dt
            await in_thread(self.book.delete, uid, ONE, original)
        else:
            await in_thread(self.book.delete, uid, ALL)

    @staticmethod
    async def _save_copy(app, client, message) -> None:
        app.pending += 1
        try:
            await in_thread(client.save_sent, message)
        except Exception as error:
            app.notify(
                f"Your answer was sent, but no copy was saved in Sent: {error}",
                severity="warning", markup=False,
            )
        finally:
            app.pending -= 1


def event_from(email: Email) -> Event:
    """An event with everything that can be worked out from a message."""
    if invite := invites.find([email]):
        event = from_component(invite.components[0])
        return Event(event.title, event.start, event.end, event.location, event.notes, event.rrule, 10)
    now = events.now()
    try:
        sent = events.localize(parsedate_to_datetime(email.date))
    except (ValueError, TypeError, OverflowError):
        sent = now
    title = re.sub(r"^(?:(?:re|fwd?|aw)\s*:\s*)+", "", email.subject, flags=re.IGNORECASE) or "Untitled"
    own = "\n".join(line for line in email.body.splitlines() if not line.startswith(">"))
    # "Tomorrow" in a message means the day after it was sent.
    found = find_when(own, sent) or find_when(email.subject, sent)
    event = blank(now.date() + DAY, title)
    link = meeting_link(own)
    excerpt = own.strip()[:800]
    return Event(
        title=title,
        start=found[0] if found else event.start,
        end=found[1] if found else event.end,
        location=link if MEETING.search(link) else "",
        notes=f"From an email by {email.sender}\n\n{excerpt}".strip(),
        remind=event.remind,
    )


class CalendarActions:
    """What the mail screen can do with the calendar."""

    def action_calendar(self) -> None:
        self.app.push_screen(CalendarScreen())

    def action_make_event(self) -> None:
        if email := self._open_email():
            event = event_from(email)
            self.app.push_screen(EventForm(event), lambda saved: saved and self.app.calendar_watch.tick())

    def action_invite(self) -> None:
        email = next((e for e in self.emails if invites.find([e])), None)
        if email is None:
            self.notify("No invitation in the open message")
            return
        self.app.push_screen(InviteCard(invites.find([email]), email.sender, self._open_source().client))
