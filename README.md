# gmail-tui

A terminal mail client for Gmail and Yahoo, built with [Textual](https://textual.textualize.io).

You can read and search mail, reply, forward, send attachments, archive, star, and switch between accounts. It talks to both providers over IMAP and SMTP.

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
| `Space` | Mark conversations, then archive, trash, star, snooze or read them together |
| `U` | Undo the last archive, trash or snooze |
| `T` | Sprint through the inbox |
| `z` / `Z` | Snooze / show what's snoozed |
| `w` / `W` | Remind me if there's no reply / show who I'm waiting on |
| `L` | Group the inbox into lanes |
| `Ctrl+R` | Refresh |
| `Ctrl+S` | Send, while composing |
| `?` | Show all keys |
| `Ctrl+Q` | Quit |

In Gmail, search accepts the same operators as the website, such as `from:sam has:attachment`. In Yahoo it's a plain text search.

## Getting through the inbox

**Sprint** (`T`) shows one conversation at a time, with an optional timer. Press `e` to archive, `d` to trash, `s` to star, `z` to snooze, `r` to put it aside for a reply, `Space` to skip and `o` to read all of it. `u` takes back up to 20 decisions, one by one. Archiving, trashing and starring are held until you're 20 cards further or leave the sprint, and quitting waits for them. The summary shows your pace and how many days in a row you've done this. A sprint doesn't mark mail as read.

**Undo** (`U`) in the list works for 6 seconds after you archive or trash something. The change isn't sent until then. Later than that, move it back from Trash or the archive in your provider's own app.

**Snooze** (`z`) hides a conversation until a time you pick or type, such as `tonight`, `fri 3pm`, `2h` or `jan 5`. It then returns to the top of the inbox, or earlier if a new message arrives. Snoozing works in this app only: the mail stays in your inbox on your phone and on the website.

**Waiting on** (`w`, `W`) reminds you when a conversation, sent or received, has had no reply by a certain time. The list also has the conversations you put aside in a sprint. A reply from either side settles them. Reminders appear while the mail list is open.

**Lanes** (`L`) split the inbox into People, Newsletters and Notifications, going by the headers and the sender's address. Nothing is moved.

Snoozes and reminders are stored in `~/.config/gmail-tui/later.json`, including the names and subjects, and are readable only by you.

## Settings

Choose Settings on the home screen to change:

- the color scheme, from a list or with your own colors
- how many messages load at a time, and how often the inbox refreshes
- whether opening a message marks it as read
- where attachments are saved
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
