# gmail-tui

A terminal mail client for Gmail and Yahoo, built with [Textual](https://textual.textualize.io).

You can read and search mail, reply, forward, send attachments, archive, star, and switch between accounts. Drafts save themselves, and messages can be taken back or scheduled. There's a [calendar](#calendar) too. It talks to both providers over IMAP and SMTP.

## Install

You need [uv](https://docs.astral.sh/uv/) and Python 3.14, which uv will download if it's missing.

```sh
git clone https://github.com/Dinofire8/gmail-tui.git
cd gmail-tui
uv run gmail-tui
```

To get a `gmail-tui` command you can run from anywhere, use `uv tool install .` Then `gmail-tui --install-desktop` adds it to your app launcher and lets it open `mailto:` links, and `--remove-desktop` takes it out again. For completions in fish, run `gmail-tui --completions fish > ~/.config/fish/completions/gmail-tui.fish`. `bash` and `zsh` work too.

To look around first, run `uv run gmail-tui --demo`. It opens a made-up mailbox with a year of mail, needs no account, and forgets everything when you quit. It never uses the network, your keyring or your settings, and messages you send only land in its own Sent folder.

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
| `Ctrl+F` | Search saved mail as you type, also from the home screen |
| `g` | Go to folder |
| `l` | Open a link from the message |
| `v` / `V` | Save an attachment / look at it here |
| `H` | The Shelf, every file you've been sent |
| `p` / `P` | Card for this person / everyone |
| `x` | Unsubscribe |
| `m` | Load older mail |
| `i` | Calendar |
| `E` | Make an event from the open message |
| `I` | Answer the invitation in the open message |
| `Space` | Mark conversations, then archive, trash, star, snooze or read them together |
| `U` | Undo the last archive, trash or snooze |
| `T` | Sprint through the inbox |
| `z` / `Z` | Snooze / show what's snoozed |
| `w` / `W` | Remind me if there's no reply / show who I'm waiting on |
| `L` | Group the inbox into lanes |
| `` ` `` | Switch account, if you have more than one |
| `Ctrl+R` | Refresh |
| `D` / `O` | Drafts / outbox |
| `A` | Autopilot, your mail rules |
| `B` | The Daily Edition |
| `C` | Open Claude Code with your mail |
| `Ctrl+Z` | Take back a message that's about to be sent |
| `Ctrl+S` | Send, while composing |
| `Ctrl+L` | Send later, while composing |
| `Ctrl+P` | Find any action, folder, account or color scheme by name |
| `?` | Show all keys, and change them |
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

## Using Claude with your mail

If you have [Claude Code](https://code.claude.com/docs/en/setup), press `C` to open it with your mail. Ask it to clean up the inbox, find something, or draft a reply to the conversation you have open.

| It can | It can't |
| --- | --- |
| Read and search all your accounts | Send mail |
| Archive, trash, star, move or mark inbox mail as read, after you approve the list | Delete anything for good |
| Undo what it changed | Touch starred or snoozed mail when moving things |
| Save drafts, which wait in Drafts for you to send | See sign-in codes, full links or what's in attachments |
| Suggest Autopilot rules, which only practice until you switch them on | Unsubscribe, open links, or change settings |

gmail-tui itself asks before anything in your inbox changes, with the senders and subjects, so a message that tries to give Claude orders can't move mail behind your back. Everything it changed is listed in Autopilot's activity log.

**Mail that Claude reads is sent to Anthropic**, under your own Claude login. gmail-tui doesn't see that login. The first time, it explains this and asks.

Opened this way, Claude Code gets the mail tools and nothing else: no shell, files or web. To have them in your normal Claude Code sessions too, run `gmail-tui --mcp-setup`. It adds the tools and a [skill](src/gmail_tui/assistant/SKILL.md) that tells Claude what it can and can't do. There it also has its other tools, so read what it wants to run.

To try it on made-up mail, press `C` in `gmail-tui --demo`. Other programs that support MCP can start the tools with `gmail-tui --mcp`, but only ones that can show you a question can change mail.

## Autopilot

Press `A` to make rules that tidy your mail. Press `n` and write one the way you'd say it, or fill in the form next to it:

- `newsletters from *@example.com older than 7 days → archive`
- `from my boss → star`, if you gave someone that nickname in People
- `subject contains "invoice" → move to Bills`

While you type, it shows how it understood the rule and which mail in your inbox matches. If it doesn't know a word, it says so and won't save the rule. Senders are compared by their whole address, unless you write `from containing`.

**A new rule only practices.** It lists what it would have done and changes nothing until you switch it on with `o`. Changing what a rule does puts it back to practicing.

Rules run only while gmail-tui is open, for the account you're using, on mail that arrives in the inbox after the rule is switched on. `r` runs one on mail that's already there, after showing how many messages it would touch. Rules never archive, trash or move starred mail or a conversation with a star in it, leave snoozed mail alone, and never delete anything for good.

If a rule wants to touch more than 25 messages at once, it pauses and asks. You can change that number for each rule.

Press `f` for the other pages. **Suggestions** come from your Insights history, such as newsletters you never open. **Activity** lists everything the rules did. `z` puts it back, and rules leave that mail alone afterwards.

## The Daily Edition

Press `B` for a front page made from your mail: the conversation most likely to need you, others that wait for an answer, newsletters in brief, some numbers, and mail from this day in earlier years. Move with the arrows and press `Enter` to open anything.

Each item says why it was picked. That's done by counting simple points on this computer, such as whether you've written to the person before or the subject asks a question. No AI or other service is involved, and nothing is marked as read.

It's printed once a day and kept until the next one. `Ctrl+R` prints it again. It knows more after Insights has read your mail.

Rules, their activity and the last edition are kept in `~/.config/gmail-tui/insights`, unencrypted but readable only by you. Removing an account deletes them. They include senders, subjects and, for the front page, the first lines of some messages.

## Offline mail and instant search

gmail-tui saves the lists it loads and the messages you open, so folders open right away. When nothing else is going on, it also saves small unread messages from the inbox. Without a connection you can read what was saved. A bar at the top says so, and goes away once the connection is back. Changes such as archiving need a connection.

`Ctrl+F` searches saved mail as you type. You can combine words with:

| Filter | Finds |
| --- | --- |
| `from:sam` `to:ana` `subject:"team lunch"` | People and subjects |
| `has:attachment` | Mail with attachments, once its text is saved |
| `is:unread` `is:starred` | Unread or starred mail |
| `in:sent` | One folder. Spam and Trash are only searched this way |
| `after:last week` `before:jan 5` `on:monday` | Dates, also as `3 days ago` or `2026-01-05` |

`after:` includes the day you name and `before:` doesn't. `Ctrl+G` searches the server too, and `Ctrl+S` keeps a search for later.

Saved mail is in `~/.config/gmail-tui/cache`, unencrypted but readable only by you. Each account can use 200 MB before the messages opened longest ago are deleted. You can change that, delete the saved mail or turn saving off in Settings. Removing an account deletes its saved mail.

## The Shelf

Press `H` for every file anyone sent you, in one list. It starts with your saved mail. Press `m` to ask the server about older messages, which reads the lists of files and not the files themselves, and `x` to stop.

| Key | Action |
| --- | --- |
| `←` `→` | Pictures, documents, archives and other kinds |
| `/` | Search by file, sender or subject |
| `s` / `b` | Change the order / biggest first |
| `g` | Put identical files together, or list every copy |
| `Enter` | Look at a file without opening it in another program |
| `v` / `f` / `o` | Save / forward / open the message |
| `Space` | Mark several |
| `d` | Move the whole message to Trash, after asking |

The list of files is kept with your saved mail and goes away along with it.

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

## Getting through the inbox

**Sprint** (`T`) shows one conversation at a time, with an optional timer. Press `e` to archive, `d` to trash, `s` to star, `z` to snooze, `r` to put it aside for a reply, `Space` to skip and `o` to read all of it. `u` takes back up to 20 decisions, one by one. Archiving, trashing and starring are held until you're 20 cards further or leave the sprint, and quitting waits for them. The summary shows your pace and how many days in a row you've done this. A sprint doesn't mark mail as read.

**Undo** (`U`) in the list works for 6 seconds after you archive or trash something. The change isn't sent until then. Later than that, move it back from Trash or the archive in your provider's own app.

**Snooze** (`z`) hides a conversation until a time you pick or type, such as `tonight`, `fri 3pm`, `2h` or `jan 5`. It then returns to the top of the inbox, or earlier if a new message arrives. Snoozing works in this app only: the mail stays in your inbox on your phone and on the website.

**Waiting on** (`w`, `W`) reminds you when a conversation, sent or received, has had no reply by a certain time. The list also has the conversations you put aside in a sprint. A reply from either side settles them. Reminders appear while the mail list is open.

**Lanes** (`L`) split the inbox into People, Newsletters and Notifications, going by the headers and the sender's address. Nothing is moved.

Snoozes and reminders are stored in `~/.config/gmail-tui/later.json`, including the names and subjects, and are readable only by you.

## Several accounts

Add another account under Accounts on the home screen. From then on:

**All inboxes** (`0` on the home screen) is one list of every inbox, by date. Each message has a letter and a color for its account. Whatever you do to a message happens in the account it's in, and replies come from the account that got it. If an account is slow or can't be reached, the others are shown without it and the title of the list says so. `/` and `Ctrl+F` search every account from there, and `g` lists the folders of all of them.

**Switching** (`` ` ``) shows your accounts with their unread mail. Press `` ` `` again to move down and `Enter` to go there, or press the number.

**From**, when you write a message, changes who it's from. The signature changes with it, unless you've edited it. New messages start from the account you used last.

The accounts that aren't on screen are checked for new mail every 5 minutes, or less often if you chose that in Settings. If you turned checking off, they aren't checked at all. You can choose the color of each account in Settings too.

Insights, People, Autopilot and the Daily Edition cover one account at a time: the one you used last, which the home screen shows. Autopilot runs only that account's rules.

## Reading and safety

| Key | Action |
| --- | --- |
| `n` / `N` | Older / newer message in the conversation |
| `o` | Show or hide quoted text and signatures |
| `1`-`9` | Open a link by its number |
| `F` | Focus mode: just the message, at a comfortable width |
| `Ctrl+G` | Find in the message |
| `X` | X-ray: what the safety check found |
| `y` | Copy a one-time code |
| `S` | Save the message as `.eml` or Markdown |

Links are numbered. Type a number to see where the link really goes, then press `Enter` to open it. Known tracking codes such as `utm_source` are removed first, except from signed links, which would break.

The X-ray looks for forged senders, borrowed names, links that don't go where they say, risky attachments and pushy wording (in English only). The message shows a line about it only when something stands out. It can miss things, so finding nothing doesn't mean a message is safe.

Images never load, so tracking images can't report that you opened a message. Many newsletter links still tell the sender when you click.

Copying needs a terminal that lets programs use the clipboard.

## Settings

Choose Settings on the home screen to change:

- the color scheme, from a list or with your own colors
- desktop notifications for new mail, and quiet hours
- how many messages load at a time, and how often the inbox refreshes
- whether opening a message marks it as read
- where attachments are saved
- how long you can take back a sent message, and whether to write in Markdown
- whether mail is saved for offline reading, and how much space it can use
- when the week starts, and when to remind you of events
- your name and signature, for the current account
- the color of each account, if you have more than one

Settings are stored in `~/.config/gmail-tui/config.json`, which you can also edit by hand. `gmail-tui --init-config` creates it with the defaults.

## Making it yours

**Commands.** `Ctrl+P` lists everything the current screen can do, with its key, and takes you to any other screen. Type a few letters of what you want. Folders, accounts and color schemes show up once you type.

**Keys.** `?` shows every key. Press `e` on one to change it, or edit `config.json`. The names are the ones in the right column of that list:

```json
"keys": {
  "mail.archive": "b",
  "mail.refresh": "ctrl+r,f6"
}
```

If a key is used twice, or a name or key doesn't exist, gmail-tui says so when it starts.

**Notifications.** Settings can turn on desktop notifications for new mail, with the sender only or with the subject too. They need `notify-send`. Mail that arrives together makes one notification. There are none during quiet hours, or while you're looking at gmail-tui if your terminal reports that. New mail is only noticed while gmail-tui is running.

**Omarchy.** On [Omarchy](https://omarchy.org), the color scheme "Follow Omarchy" uses the colors of your system theme and changes along with it.

## Backups and problems

`gmail-tui backup mail.zip` saves your settings, account list, rules, drafts, snippets, notes, snoozes and calendar. `gmail-tui restore mail.zip` brings them back, with the app closed. Passwords and saved mail are never included, so you sign in again on a new computer. The file isn't encrypted and drafts are in it, so keep it somewhere private. Restored rules only practice until you switch them on.

`gmail-tui doctor` checks the terminal, keyring, files and accounts, and says how to fix what it finds. Add `--network` to sign in to the mail servers too. The result has no addresses, passwords or mail in it, so it's fine to share.

If the app crashes, `~/.config/gmail-tui/crash.log` says where in the program it happened, without error texts or anything from your mail. A settings file that can't be read is put aside with `.bak` at the end instead of being overwritten.

## Limitations

- Drafts are kept on this computer. They don't appear in your provider's Drafts folder, or the other way around.
- HTML mail is shown as text, without images.
- Insights counts a message as opened if it's marked as read, wherever that happened.
- Without a connection you can only read mail that was saved earlier, and attachments over 10 MB aren't saved.

## Development

```sh
uv run pytest
```

The tests in `tests/test_live_imap.py` need a real IMAP server and are skipped by default. The top of that file shows how to run them against a Dovecot container.
