# telegram-reposter

Forward new Telegram posts into other chats from your own account.

You list the chats to read and the chats to send to. While `telegram-reposter run` is running, every new post in the chats it reads is forwarded to those chats, from your account, as if you pressed "Forward" yourself.

## What it does not do yet

- Posts made while it is stopped are not sent later. It forwards from the moment it logs `_run.ready`.
- Posts Telegram leaves out of its updates after a long disconnect are not fetched back.
- An album arrives as separate messages, one per photo.
- It only forwards, so each post keeps its "Forwarded from" header.
- When Telegram asks it to wait more than a minute before the next forward (`FLOOD_WAIT`, or a target group's slow mode), that target misses the post and `_repost.error` is logged. A shorter wait is waited out, and no other post is sent while it lasts.

## Install

You need [`git`](https://git-scm.com/downloads) and [`uv`](https://docs.astral.sh/uv/getting-started/installation/) 0.9.17 or newer: `uv self update` upgrades it if you used the installer script, otherwise upgrade it the way you installed it.

```sh
uv tool install --python 3.14 --exclude-newer "7 days" git+https://github.com/Danipulok/telegram-reposter
```

`uv tool upgrade telegram-reposter` updates it, keeping the 7-day wait, and `uv tool uninstall telegram-reposter` removes it.

## Set up

1. Register an app at https://my.telegram.org/apps and note its `api_id` and `api_hash`.
2. Put them in the environment; every start needs them, not only the first. If Telegram answers `The api_id/api_hash combination is invalid`, copy the two values again and start again:

   ```sh
   export TELEGRAM_API_ID='your api_id'
   export TELEGRAM_API_HASH='your api_hash'
   ```

3. Copy [`config.example.yaml`](config.example.yaml) to a folder of its own and edit it:

   ```sh
   mkdir -p ~/reposter
   curl -o ~/reposter/config.yaml https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/config.example.yaml
   ```

   - `session`: a name of letters, digits, `_` or `-`; the login is kept in `<session>.session` beside the config, readable only by you on Linux and macOS. Keep that file private: it is your logged-in account.
   - `routes`: each route has a `name`, `sources` and `targets`. The `name` is your label for the route, shown in the logs; each route needs its own.
   - `sources.chats`: ids of the chats to read: channels, groups, private chats. `sources.folders`: names of your chat folders; every chat added to them one by one is read, except one you have left and one that restricts forwarding ("Restrict saving content"). A folder that picks chats by type or excludes some (muted, read, archived) makes it refuse to start, and so does a name no folder has or two folders share.
   - `targets`: chat ids every new post goes to.

   Put a name in quotes when it is a whole number (`session: "2024"`) or `null`: YAML reads it as a number or as nothing otherwise.

   A chat is never both read and sent to: a chat that is a target of any route cannot be in `sources.chats`, and a folder chat that is a target is skipped. Two routes reading one chat and sharing a target send it the post once. The copy Telegram makes of a channel post in the channel's discussion group is not sent: read the channel itself for its posts.

   A chat id is the number Telegram gives the chat, such as `-1001234567890` for a channel. Open the chat at https://web.telegram.org/a/ and the id is the part of the address after `#`.

   Your account must be a member of every source group and channel, have a chat open with every source person or bot, and be allowed to post in every target. An id of a chat the account has none with, or a source that restricts forwarding, makes it refuse to start; a target it cannot post to logs `_repost.error` at the first post. A route left with no chat to read, because its folders hold only targets or chats it cannot read, makes it refuse to start too. Forwarding restrictions are checked only on channels and groups, so a private chat that restricts forwarding is read anyway, and each of its posts logs `_repost.error`.

## Run

```sh
cd ~/reposter
telegram-reposter run config.yaml
```

The first start prints the banner of `kurigram`, the Telegram library it uses, then asks for your phone number (`Enter phone number or bot token:`; type it as `+` and the country code, never a bot token, then `y` to confirm it), the login code Telegram sends you, an email and the code sent to it if Telegram asks for one, and your two-step verification password if you set one, so run it once in a terminal; Ctrl+C at one of these prompts takes effect after Enter. Later starts reuse the session file and need no terminal.

It runs until you stop it with Ctrl+C, or with `SIGTERM` as a service manager does; either still sends the posts already received before it exits. A post of a private chat or basic group comes with one more request to Telegram, so one whose request is still running when the stop begins is lost, and in a burst such posts may be sent out of order. It also stops by itself when Telegram ends the login, as when you log it out from another device: it names the session file, which you delete before running it once in a terminal to log in again. So does a login whose key Telegram no longer knows, with `Telegram no longer knows this login (transport error -404)` and the same session file to delete. A banned or deleted account stops it too, with Telegram's own message. So does a reconnect Telegram refuses for good, with `Telegram refused to reconnect (...); start it again`, so a service manager can start it again. Folders are read once at start, so a chat added to a folder is read after the next start. Run only one `telegram-reposter` per session file: nothing stops a second one on the same file, and Telegram may end a login two connections use at once (`AUTH_KEY_DUPLICATED`). `kurigram` writes each Telegram error it does not know yet into `unknown_errors.txt` in the folder you run it from, so run it from a folder it can write, such as the config's: in a folder it cannot write, `kurigram` sends the request again for about 10 seconds, logging `Permission denied: 'unknown_errors.txt'` each time, and the request then fails as timed out.

It logs these events to stderr, coloured in a terminal or when `FORCE_COLOR` is set, never when `NO_COLOR` is set, and `kurigram` logs its own lines there too, such as a reconnect, with the time:

- `_run.ready`: it started, with the number of chats each route reads.
- `_repost.send`: a post went to a target.
- `_repost.error`: a target refused a post (you cannot write there, or Telegram timed out); the other targets still get it. This one also prints the traceback.
- `_forward.wait`: a target group's slow mode asked it to wait `seconds` before the post goes there.
- `_repost.skip`: Telegram ended the login, banned or deleted the account, refused a reconnect for good or no longer knows the login's key, so the post is not sent to this target or the ones after it, as every request would fail; it is stopping.
- `parse_read_message.error`: a new post of a chat a route reads could not be read (Telegram refused, or timed out), so it is not sent. This one also prints the traceback.
- `handle_updates.error`: `kurigram` asked Telegram about a batch of new posts and that request failed, so none of them is sent. It asks for each new post of a private chat or basic group, where any failed request logs this, and for the senders of a channel or supergroup post it does not know, whether a route reads that chat or not: there it sends the post anyway after a timeout, a lost connection or a refusal it expects (`CHANNEL_PRIVATE`, `PERSISTENT_TIMESTAMP_*`), and only another refusal logs this. This one also prints the traceback.
- `CommittingStorage._committed.error`: the session file could not be written, on a full disk for one. Forwarding goes on, since it needs nothing new from the file; free the disk so the next write lands.
- `_watchdog_ended.error`: after 15 minutes with no update, `kurigram` checks in with Telegram (`updates.getState`), and that request failed (no network, or Telegram timed out). It does not check in again until the next start, so a connection on which Telegram goes quiet stays quiet; restart it to bring the check back.
- `on_message.upgrade`: Telegram moved a group a route reads into a new supergroup, with a new id. Nothing more is sent from it until you put the new id in the config and restart.

## Develop

You need `uv`, at the version [Install](#install) names, and [`just`](https://just.systems/man/en/packages.html).

```sh
just install
just ci
```

## License

Copyright (c) 2026-present Danipulok.

`telegram-reposter` is licensed under the [GNU Affero General Public License, version 3 or later](LICENSE). You can use, change and share it. If you give a copy to others, changed or not, or let others use a changed copy over a network, you must share its source under the same license.
