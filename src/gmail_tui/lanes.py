"""Sorting the inbox into people, newsletters and notifications, from headers alone."""

import re

from gmail_tui.models import Summary, Thread, split_addresses

PEOPLE, NEWSLETTERS, NOTIFICATIONS = "People", "Newsletters", "Notifications"
LANES = [PEOPLE, NEWSLETTERS, NOTIFICATIONS]
ROBOT = re.compile(
    r"(^|[-_.+])(no|do-?not|donot)[-_.]?reply|^(notifications?|notify|alerts?|mailer-daemon|"
    r"postmaster|automated|system|bounces?|updates?|security|receipts?)([-_.+]|$)"
)


def lane(message: Summary) -> str:
    addresses = split_addresses(message.sender)
    local = addresses[0][1].rpartition("@")[0].lower() if addresses else ""
    robot = bool(ROBOT.search(local))
    if message.list_unsubscribe and not re.match(r"notif|alert|security|receipt", local):
        return NEWSLETTERS
    return NOTIFICATIONS if robot or message.bulk or message.list_unsubscribe else PEOPLE


def thread_lane(thread: Thread) -> str:
    """One message from a person makes it a conversation with people."""
    lanes = {lane(m) for m in thread.messages}
    return PEOPLE if PEOPLE in lanes else lane(thread.latest)
