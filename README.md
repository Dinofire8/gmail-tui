# gmail-tui

A terminal mail client for Gmail and Yahoo, built with [Textual](https://textual.textualize.io).

You can read and search mail, reply, forward, send attachments, archive, star, and switch between accounts. Drafts save themselves, and messages can be taken back or scheduled. It talks to both providers over IMAP and SMTP.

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
| `p` / `P` | Card for this person / everyone |
| `x` | Unsubscribe |
| `m` | Load older mail |
| `Ctrl+R` | Refresh |
| `D` / `O` | Drafts / outbox |
| `A` | Autopilot, your mail rules |
| `B` | The Daily Edition |
| `Ctrl+Z` | Take back a message that's about to be sent |
| `Ctrl+S` | Send, while composing |
| `Ctrl+L` | Send later, while composing |
| `?` | Show all keys |
| `Ctrl+Q` | Quit |

In Gmail, search accepts the same operators as the website, such as `from:sam has:attachment`. In Yahoo it's a plain text search.

## Writing and sending

Messages are saved as you type, attachments included. Closing one keeps it in Drafts, and `F8` discards it.

After `Ctrl+S` there are 10 seconds to change your mind. A bar counts down, and `Ctrl+Z` opens the message again as it was. If a message looks unfinished, for example if it mentions an attachment that isn't there, you're asked first.

`Ctrl+L` sends later. Type a time such as `in 2 hours`, `tomorrow 8am` or `mon 9:00`, and the exact date is shown before you confirm. Messages are sent only while gmail-tui is running. Any that came due while it was closed go out the next time you open it, after a short countdown.

Messages that couldn't be sent stay in the outbox until you retry, edit or delete them. If the app or the connection died in the middle of sending, the outbox says the message may have been sent and never retries by itself. It can look in your Sent folder to find out.

`Ctrl+T` inserts a snippet. `{name}`, `{date}` and a few others are filled in, and `Ctrl+N` jumps to the blanks that are left. `Ctrl+G` turns on Markdown, which sends formatted text along with a plain copy.

Drafts, the outbox and snippets are kept in `~/.config/gmail-tui`, unencrypted but readable only by you.

## Insights

Choose Insights on the home screen to see what your mailbox looks like: a year of mail by day, your busiest hours, who writes the most, and how fast you reply. The first time, it reads the headers of the last 2,000 messages in each folder. Press `m` to go further back and `Ctrl+R` to read them again.

**Declutter** (`d`) lists the senders you ignore the most. `x` unsubscribes and `t` moves everything from that sender to Trash. It counts the messages on the server and asks first, leaves starred mail alone, and never deletes anything for good.

**Unsubscribing** always asks first and shows which site or address it will contact. It uses the sender's one-click request if there is one, then email, then a page in your browser. Senders who are still mailing you 10 days later are marked.

**People** (`p`, or `P` while reading mail) shows how often you write with someone, who is waiting for your reply, and who you're losing touch with. You can add a nickname and a note, which only you see. The same people are suggested when you type an address.

This is kept in `~/.config/gmail-tui/insights`, readable only by you: senders, recipients, subjects and dates, but no message text. The Daily Edition keeps its own file, described below. Removing an account deletes its mail history from there, but keeps your notes and the list of what you unsubscribed from.

## Autopilot

Press `A` to make rules that tidy your mail. Press `n` and write one the way you'd say it, or fill in the form next to it:

- `newsletters from *@example.com older than 7 days → archive`
- `from my boss → star`, if you gave someone that nickname in People
- `subject contains "invoice" → move to Bills`

While you type, it shows how it understood the rule and which mail in your inbox matches. If it doesn't know a word, it says so and won't save the rule. Senders are compared by their whole address, unless you write `from containing`.

**A new rule only practices.** It lists what it would have done and changes nothing until you switch it on with `o`. Changing what a rule does puts it back to practicing.

Rules run only while gmail-tui is open, for the account you're using, on mail that arrives in the inbox after the rule is switched on. `r` runs one on mail that's already there, after showing how many messages it would touch. Rules never archive, trash or move starred mail or a conversation with a star in it, and never delete anything for good.

If a rule wants to touch more than 25 messages at once, it pauses and asks. You can change that number for each rule.

Press `f` for the other pages. **Suggestions** come from your Insights history, such as newsletters you never open. **Activity** lists everything the rules did. `z` puts it back, and rules leave that mail alone afterwards.

## The Daily Edition

Press `B` for a front page made from your mail: the conversation most likely to need you, others that wait for an answer, newsletters in brief, some numbers, and mail from this day in earlier years. Move with the arrows and press `Enter` to open anything.

Each item says why it was picked. That's done by counting simple points on this computer, such as whether you've written to the person before or the subject asks a question. No AI or other service is involved, and nothing is marked as read.

It's printed once a day and kept until the next one. `Ctrl+R` prints it again. It knows more after Insights has read your mail.

Rules, their activity and the last edition are kept in `~/.config/gmail-tui/insights`, unencrypted but readable only by you. Removing an account deletes them. They include senders, subjects and, for the front page, the first lines of some messages.

## Settings

Choose Settings on the home screen to change:

- the color scheme, from a list or with your own colors
- how many messages load at a time, and how often the inbox refreshes
- whether opening a message marks it as read
- where attachments are saved
- how long you can take back a sent message, and whether to write in Markdown
- your name and signature, for the current account

Settings are stored in `~/.config/gmail-tui/config.json`, which you can also edit by hand. `gmail-tui --init-config` creates it with the defaults.

## Limitations

- Drafts are kept on this computer. They don't appear in your provider's Drafts folder, or the other way around.
- HTML mail is shown as text, without images.
- Messages aren't cached, so you need a connection to read mail.
- Insights counts a message as opened if it's marked as read, wherever that happened.

## Development

```sh
uv run pytest
```

The tests in `tests/test_live_imap.py` need a real IMAP server and are skipped by default. The top of that file shows how to run them against a Dovecot container.
