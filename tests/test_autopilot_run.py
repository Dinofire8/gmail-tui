import time
from dataclasses import asdict
from datetime import datetime, timedelta

import pytest

from gmail_tui import autopilot, store
from gmail_tui.accounts import Account
from gmail_tui.autopilot import MANUAL, PRACTICE, Rule
from gmail_tui.autopilot_run import (
    InboxMail, held_mail, let_go, run_by_hand, run_rules, survey, undo,
)
from gmail_tui.jsonfile import write_json
from gmail_tui.later import FILE, SNOOZE, Item
from gmail_tui.offline import CachedClient

from fake_imap import Server, ServerClient

ME = "me@example.com"
ANN, SHOP = "Ann <ann@example.org>", "Shop <deals@shop.example.com>"


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def mail(server):
    return InboxMail(ServerClient(Account(ME, "yahoo"), server))


def keep(*rules):
    with autopilot.changing(ME, create=True) as book:
        for rule in rules:
            book.put(rule)


def shop(**changes):
    return Rule(**({"senders": ["deals@shop.example.com"], "move": "archive", "on": True,
                    "since": int(time.time()) - 5} | changes))


def log():
    return autopilot.load(ME).log


def test_only_mail_that_arrives_after_the_rule(server, mail):
    server.add(SHOP, "old")
    keep(shop())
    run_rules(mail)
    assert server.subjects("INBOX") == ["old"]
    server.add(SHOP, "new")
    server.add(ANN, "lunch")
    server.add(SHOP, "moved here by hand", date=datetime.now() - timedelta(days=3))
    report = run_rules(mail)
    assert [e.subject for e in report.done[0].items] == ["new"]
    assert server.subjects("INBOX") == ["old", "lunch", "moved here by hand"]
    assert server.subjects("Archive") == ["new"]
    assert not run_rules(mail).done


def test_practice_changes_nothing(server, mail):
    rule = shop(on=False)
    keep(rule)
    run_rules(mail)
    server.add(SHOP, "new")
    before = len(server.log)
    assert not run_rules(mail).done
    assert {c[0] for c in server.log[before:]} == {"SEARCH", "FETCH"}
    assert log()[0].kind == PRACTICE and log()[0].items[0].subject == "new"
    run_rules(mail)
    assert len(log()[0].items) == 1
    # Switching it on doesn't reach back to mail it only practiced on.
    rule.on, rule.since = True, int(time.time())
    keep(rule)
    run_rules(mail)
    assert server.subjects("INBOX") == ["new"]


def test_starred_mail_stays_even_if_starred_at_the_last_moment(server, mail):
    keep(shop(move="trash"))
    run_rules(mail)
    server.add(SHOP, "starred", flags=["\\Flagged"])
    server.add(SHOP, "late")
    plain = mail.carry_out

    def star_first(rule, items):
        server.boxes["INBOX"][1].flags.add("\\Flagged")
        return plain(rule, items)

    mail.carry_out = star_first
    assert not run_rules(mail).done
    assert server.subjects("INBOX") == ["starred", "late"] and not server.boxes["Trash"]


def test_a_rule_that_stars_protects_from_the_next(server, mail):
    keep(Rule(senders=["*@shop.example.com"], subject_has=["order"], star=True, on=True), shop())
    run_rules(mail)
    server.add(SHOP, "your order")
    server.add(SHOP, "sale")
    run_rules(mail)
    assert server.subjects("INBOX") == ["your order"] and server.subjects("Archive") == ["sale"]


def test_age_waits(server, mail):
    now = time.time()
    keep(shop(older=7 * 86400, since=int(now) - 5))
    run_rules(mail, now)
    server.add(SHOP, "new")
    run_rules(mail, now)
    run_rules(mail, now + 6 * 86400)
    assert server.subjects("INBOX") == ["new"]
    run_rules(mail, now + 7 * 86400 + 60)
    assert server.subjects("Archive") == ["new"]


def test_too_many_pauses_the_rule_until_decided(server, mail):
    rule = shop(cap=2)
    keep(rule)
    run_rules(mail)
    for i in range(3):
        server.add(SHOP, str(i))
    assert [r.id for r in run_rules(mail).held] == [rule.id]
    assert len(server.boxes["INBOX"]) == 3 and autopilot.load(ME).state(rule).held == 3
    server.add(SHOP, "3")
    assert not run_rules(mail).held  # stays paused
    waiting = held_mail(mail, rule, time.time()).items
    assert len(waiting) == 4
    run, error = run_by_hand(mail, rule, waiting[:3], lambda done: True)
    let_go(ME, rule, waiting[3:])
    assert not error and run.kind == MANUAL and server.subjects("INBOX") == ["3"]
    server.add(SHOP, "4")
    run_rules(mail)
    assert server.subjects("INBOX") == ["3"] and len(server.boxes["Archive"]) == 4


@pytest.mark.parametrize("capabilities", [("MOVE", "UIDPLUS"), ("UIDPLUS",), ("MOVE",)])
def test_undo_puts_it_back_and_it_stays(server, mail, capabilities):
    server.capabilities = capabilities
    keep(shop(mark_read=True), Rule(lists=False, move="trash", on=True))
    run_rules(mail)
    server.add(SHOP, "a", flags=["\\Seen"])
    server.add(SHOP, "b", Message_ID="" if "UIDPLUS" in capabilities else "<b@x>")
    run_rules(mail)
    assert not server.boxes["INBOX"] and server.boxes["Archive"][1].flags >= {"\\Seen"}
    assert undo(mail, log()[0].id) == (2, [])
    assert not server.boxes["Archive"]
    assert [(m.headers["Subject"], "\\Seen" in m.flags) for m in server.boxes["INBOX"]] == [("a", True), ("b", False)]
    assert {e.state for e in log()[0].items} == {"undone"}
    run_rules(mail)
    assert len(server.boxes["INBOX"]) == 2  # neither rule takes it again
    assert undo(mail, log()[0].id) == (0, [])


def test_undo_one_and_report_what_is_gone(server, mail):
    keep(shop(move="folder", folder="Work", label="Work"))
    run_rules(mail)
    for name in "abc":
        server.add(SHOP, name)
    run_rules(mail)
    run = log()[0]
    server.boxes["Work"].pop(1)
    assert undo(mail, run.id, {run.items[0].key}) == (1, [])
    count, problems = undo(mail, run.id)
    assert count == 1 and "“b” isn't in Work" in problems[0]
    assert server.subjects("INBOX") == ["a", "c"]


def test_undo_never_picks_another_message_with_the_same_uid(server, mail):
    keep(shop())
    run_rules(mail)
    server.add(SHOP, "a")
    run_rules(mail)
    server.validity["Archive"] = "8"
    server.boxes["Archive"][0].headers = server.boxes["Archive"][0].headers | {"Message-ID": "<other@x>"}
    count, problems = undo(mail, log()[0].id)
    assert count == 0 and problems and not server.boxes["INBOX"]


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_broken_connection_is_logged_once(server, mail, when):
    keep(shop())
    run_rules(mail)
    server.add(SHOP, "a")
    server.fail["MOVE"] = (when, OSError("gone"))
    report = run_rules(mail)
    assert len(report.done) == 1 and [e.state for e in log()[0].items] == ["done"]
    assert server.subjects("Archive") == ["a"]
    assert undo(mail, log()[0].id)[0] == 1 and server.subjects("INBOX") == ["a"]


def test_refused_move_leaves_the_mail_for_next_time(server, mail):
    keep(shop(move="folder", folder="Gone", label="Gone"))
    run_rules(mail)
    server.add(SHOP, "a")
    report = run_rules(mail)
    assert "Gone" in report.errors[0] and not log() and server.subjects("INBOX") == ["a"]


def test_a_new_uidvalidity_starts_over(server, mail):
    keep(shop())
    run_rules(mail)
    server.validity["INBOX"] = "9"
    mail.client._validity.clear()
    mail.client._selected = None
    server.add(SHOP, "a")
    run_rules(mail)
    assert server.subjects("INBOX") == ["a"]
    server.add(SHOP, "b")
    run_rules(mail)
    assert server.subjects("INBOX") == ["a"]


def test_running_on_existing_mail(server, mail):
    old = datetime.now() - timedelta(days=90)
    for i in range(120):
        server.add(SHOP, str(i), date=old)
    server.add(SHOP, "kept", date=old, flags=["\\Flagged"])
    rule = shop(on=False)
    keep(rule)
    found, read, total = survey(mail, rule, 100, time.time())
    assert (len(found.items), found.starred, read, total) == (99, 1, 100, 121)
    steps = []
    run, error = run_by_hand(mail, rule, found.items, lambda done: steps.append(done) or done < 50)
    assert not error and len(run.items) == 50 and steps == [0, 50]
    assert len(server.boxes["Archive"]) == 50 and not autopilot.load(ME).rules[0].on


def test_never_erases_for_good(server, mail):
    keep(shop(move="trash"))
    run_rules(mail)
    server.add(SHOP, "a")
    run_rules(mail)
    assert server.subjects("Trash") == ["a"]
    assert not any(c[0] in ("EXPUNGE", "STORE") for c in server.log)


def test_switching_off_during_a_run_stops_it(server, mail):
    rule = shop(cap=100)
    keep(rule)
    run_rules(mail)
    for i in range(70):
        server.add(SHOP, str(i))
    plain = mail.carry_out

    def once(rule_, items):
        with autopilot.changing(ME) as book:
            book.rule(rule.id).on = False
        return plain(rule_, items)

    mail.carry_out = once
    run_rules(mail)
    assert len(server.boxes["Archive"]) == 50 and len(server.boxes["INBOX"]) == 20


def test_snoozed_mail_is_left_alone(server, mail):
    keep(shop())
    run_rules(mail)
    server.add(SHOP, "later", Message_ID="<later@x>")
    server.add(SHOP, "now")
    write_json(FILE, [asdict(Item(ME, SNOOZE, "<later@x>", "Shop", "later", 0, 0, time.time() + 900))])
    run_rules(mail)
    assert server.subjects("INBOX") == ["later"] and server.subjects("Archive") == ["now"]


def test_the_saved_copy_follows(server):
    account = Account(ME, "yahoo")
    client = CachedClient(ServerClient(account, server), store.open_store(ME, 10))
    mail = InboxMail(client)
    keep(shop())
    run_rules(mail)
    server.add(SHOP, "new")
    assert client.list_messages("INBOX", 10)[0]
    run_rules(mail)
    assert client.saved_list("INBOX", 10)[0] == [] and server.subjects("Archive") == ["new"]
    assert undo(mail, log()[0].id) == (1, [])
