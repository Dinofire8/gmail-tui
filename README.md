# gmail-tui

A terminal mail client for Gmail and Yahoo, built with [Textual](https://textual.textualize.io).

You can read and search mail, reply, forward, send attachments, archive, star, and switch between accounts. There's a [calendar](#calendar) too. It talks to both providers over IMAP and SMTP.

## Install

You need [uv](https://docs.astral.sh/uv/) and Python 3.14, which uv will download if it's missing.

```sh
git clone https://github.com/Dinofire8/gmail-tui.git
cd gmail-tui
uv run gmail-tui
```

To get a `gmail-tui` command you can run from anywhere, use `uv tool install .`

## Signing in

Your normal password won't work. Both providers want an app password instead: a separate code that works for one app and can be cancelled at any time. The login screen shows these same steps, with buttons that open the right pages.

### Gmail

1. Turn on [2-Step Verification](https://myaccount.google.com/signinoptions/twosv) if it isn't on already.
2. Go to [App passwords](https://myaccount.google.com/apppasswords), type a name such as `gmail-tui`, and press **Create**.
3. Copy the 16-letter code. Google shows it only once.
4. In gmail-tui, enter your email address, paste the code and press **Connect**. The spaces don't matter.

If the App passwords page says it isn't available, [Google gives these reasons](https://support.google.com/accounts/answer/185833):

- 2-Step Verification is off, or is set up only for security keys.
- It's a work, school or other organization account.
- The account has Advanced Protection.

For those accounts, try [signing in through the browser](#signing-in-through-the-browser).

Changing your Google password cancels your app passwords. If gmail-tui stops connecting afterwards, create a new code and add the account again.

### Yahoo

1. Open [Account Security](https://login.yahoo.com/account/security). Under **External connections**, click **Create app password**.
2. Type a name such as `gmail-tui` and click **Generate password**.
3. Copy the code. You can't view it again later.
4. In gmail-tui, enter your email address, paste the code and press **Connect**.

[Yahoo doesn't offer app passwords on every account](https://help.yahoo.com/kb/SLN15241.html). If the option is missing, try the browser you normally use for Yahoo, and avoid private windows. If it still isn't there, the account can't be used with gmail-tui.

### Where the code is kept

App passwords are saved in your system keyring. If there isn't one, they go in `~/.config/gmail-tui/secrets.json`, unencrypted but readable only by you.

### Signing in through the browser

This works for Google accounts that can't create app passwords, unless an administrator blocks it. You need your own OAuth client:

1. Create a project in the [Google Cloud console](https://console.cloud.google.com) and configure the OAuth consent screen with the `https://mail.google.com/` scope. Add yourself as a test user.
2. Create an OAuth client of type "Desktop app" and download its JSON.
3. Save it as `~/.config/gmail-tui/credentials.json`.

A "Sign in with Google" button will then appear on the login screen. While the Google project is in testing mode, Google expires the sign-in after 7 days.

## Keys

| Key | Action |
| --- | --- |
| `j` `k` or arrows | Move, or scroll the open message |
| `Enter` | Open |
| `Esc` | Back |
| `Tab` | Switch between the list and the message |
| `c` | Compose |
| `r` / `a` / `f` | Reply / reply all / forward |
| `e` | Archive |
| `d` | Move to Trash |
| `u` | Mark read or unread |
| `s` | Star |
| `/` | Search |
| `g` | Go to folder |
| `l` | Open a link from the message |
| `v` | Save an attachment |
| `m` | Load older mail |
| `i` | Calendar |
| `E` | Make an event from the open message |
| `I` | Answer the invitation in the open message |
| `Ctrl+R` | Refresh |
| `Ctrl+S` | Send, while composing |
| `?` | Show all keys |
| `Ctrl+Q` | Quit |

In Gmail, search accepts the same operators as the website, such as `from:sam has:attachment`. In Yahoo it's a plain text search.

## Calendar

Press `i` on the home screen or in your mail. Busier days are darker, and the pane next to the month lists what's coming up.

Press `n` and type an event the way you'd say it. You see what was understood before you save it:

- `lunch with Sam fri 1pm for 90m at Luigi's`
- `standup every weekday 9:30 until 3 mar`
- `trip to Rome jan 12-14`

| Key | Action |
| --- | --- |
| `h` `j` `k` `l` or arrows | Move by day or week |
| `[` `]` | Move by month |
| `t` / `g` | Go to today / to a date |
| `Tab` | Switch between the month and the list |
| `Enter` | Open |
| `n` / `e` / `d` | Add / edit / delete an event |
| `f` | Find free time in working hours |
| `s` | Subscriptions |

Events are kept in `~/.config/gmail-tui/calendar.ics`, a standard iCalendar file. They aren't uploaded anywhere. Reminders only appear while gmail-tui is running.

To see your Google or Yahoo calendar, press `s` and add its private iCal address. It's read-only. Anyone who has that address can read the calendar, so it's kept where your app passwords are, and only `https` works.

When a message has an invitation, press `I` to accept, decline or answer maybe. Accepting adds it to your calendar here. Your answer is emailed to the organizer unless you turn that off, and nothing is sent until you choose.

## Settings

Choose Settings on the home screen to change:

- the color scheme, from a list or with your own colors
- how many messages load at a time, and how often the inbox refreshes
- whether opening a message marks it as read
- where attachments are saved
- when the week starts, and when to remind you of events
- your name and signature, for the current account

Settings are stored in `~/.config/gmail-tui/config.json`, which you can also edit by hand. `gmail-tui --init-config` creates it with the defaults.

## Limitations

- Drafts aren't saved. Closing a message discards it, after asking.
- HTML mail is shown as text, without images.
- Nothing is cached, so you need a connection to read mail.

## Development

```sh
uv run pytest
```

The tests in `tests/test_live_imap.py` need a real IMAP server and are skipped by default. The top of that file shows how to run them against a Dovecot container.
