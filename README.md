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

Your normal password won't work. Both providers want an app password, which is a separate code you generate for one app and can revoke later.

- **Gmail:** turn on 2-Step Verification, then create a code at <https://myaccount.google.com/apppasswords>.
- **Yahoo:** open <https://login.yahoo.com/account/security> and choose "Generate app password".

The login screen has a button that opens the right page. Paste the code there and you're in.

App passwords are saved in your system keyring. If there isn't one, they go in `~/.config/gmail-tui/secrets.json`, unencrypted but readable only by you.

### Using Google OAuth instead

Some Google accounts, including many work and school ones, can't create app passwords. You can sign in through the browser if you bring your own OAuth client:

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
| `Ctrl+R` | Refresh |
| `Ctrl+S` | Send, while composing |
| `?` | Show all keys |
| `Ctrl+Q` | Quit |

In Gmail, search accepts the same operators as the website, such as `from:sam has:attachment`. In Yahoo it's a plain text search.

## Configuration

Run `gmail-tui --init-config` to create `~/.config/gmail-tui/config.json`. From there you can change the colors, the download folder, how many messages load at a time, and how often the inbox refreshes. Set `refresh_seconds` to 0 to turn off automatic refresh.

## Limitations

- Drafts aren't saved. Closing a message discards it, after asking.
- HTML mail is shown as text, without images.
- Nothing is cached, so you need a connection to read mail.

## Development

```sh
uv run pytest
```

The tests in `tests/test_live_imap.py` need a real IMAP server and are skipped by default. The top of that file shows how to run them against a Dovecot container.
