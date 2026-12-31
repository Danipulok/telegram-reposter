# Run

```sh
telegram-reposter run ~/reposter/config.yaml
```

Leave it running: every new post goes to your targets.

## Log in on the first start

Run the first start in a terminal. It asks, in this order:

| It asks | You type |
| --- | --- |
| `Enter phone number or bot token:` | Your phone number, as `+` and the country code. Never a bot token. Then `y` to confirm it. |
| The login code | The code Telegram sends you. |
| An email, if Telegram asks | The email, then the code sent to it. |
| Your password, if you set one | Your two-step verification password. |

!!! info "Only once"
    Later starts reuse the session file and need no terminal.

??? note "The banner, and `Ctrl+C` at a prompt"
    - Before the questions it prints the banner of `kurigram`, the Telegram library it uses.
    - `Ctrl+C` at one of these prompts takes effect after `Enter`.

## Stop

Press `Ctrl+C`, or send `SIGTERM` (as a service manager does). It sends the posts it already received, then exits.

??? note "What a stop leaves for the next start"
    | Case | What happens |
    | --- | --- |
    | Telegram asked a target to wait, or a send lost the connection before any of its messages was out | The post is sent at the next start. `Sender._deliver.drop` is logged for each. |
    | A post lost the connection while one of its messages was out | It is left out: it may have arrived. `Sender._deliver.drop` is logged too, or `Sender._deliver.drop_partial` when an earlier message of the post was already out. |
    | A post sent as several messages was halfway out when the wait came | It is not sent again, so its last messages are missing. `Sender._deliver.drop_partial` is logged. |
    | It stopped before `Reposting.catch_up.end`, or while it read a chat a folder change added | The rest of what came while it was stopped, and the new posts waiting behind it, are left for the next start. |

    For a chat new to a target, at start or when a folder change added it, what came there meanwhile may be left out, as [`initial_posts`](configuration.md#how-initial_posts-counts) says.

??? note "A second `Ctrl+C`"
    A post of a chat that restricts forwarding has its files downloaded and uploaded again before it is sent. That can take long for large videos. A second `Ctrl+C` stops once the parts of the file already on their way are sent, without waiting for the rest.

## One run per session file

Run only one `telegram-reposter` per session file. A second one on the same file stops with this line, or with `postgres` with the one [One schema per account](postgres.md#one-schema-per-account) gives:

``` { .text .wrap }
telegram-reposter: the session or deliveries file of <config> is locked by another telegram-reposter or another program; stop it first
```

## What it remembers

It keeps two things in `<session>.deliveries.sqlite` beside the config, or on a server as [PostgreSQL](postgres.md) says:

- which post went to which target, so a post is sent to a target once, also across a restart (with the file, a power cut can undo the last few records, and those posts are sent again);
- how far it read each chat for each target.

### Forget it all

1. Stop it.
2. Delete `<session>.deliveries.sqlite`, and the `-wal` and `-shm` files beside it if there are any. With `postgres`, empty its two tables on the server instead: `TRUNCATE "<session>".deliveries, "<session>".cursors;`.
3. Start it again.

Each chat is then read as new, as [`initial_posts`](configuration.md#how-initial_posts-counts) says. A post Telegram hands over again after that is sent again.

## Folders

A change to your chat folders takes effect while it runs.

| Change | What happens |
| --- | --- |
| A chat added to a folder | It gets its newest `initial_posts` posts at each target that is new to it, as a new chat does at start. A target it was [taken out of and put back to](configuration.md#how-initial_posts-counts) counts as new, whether a folder change took it out during this run or a run went without it, though a post it already got there is not sent again. The new posts of every chat wait behind them. |
| A chat taken out of a folder | Its new posts stop going to a target once no folder or `sources.chats` of a route sending there lists it. Posts already queued for that target still go out. |
| A folder renamed, deleted or turned into one that picks chats by type | Every chat stays read as before. `FolderWatch._reread.error` is logged. |

??? note "When it reads folders again"
    - Each time Telegram reports a change to them, and every 10 minutes, since a report missed while the connection was down never comes again.
    - The account's chats are read again only when the chats of a folder changed, or a chat in one is not read yet, such as one the account left.

## Log lines

A start that works looks like this:

``` { .text .wrap }
2026-12-30 12:32:55 [info     ] _serve.ready                   routes={'news': 2}
2026-12-30 12:32:55 [info     ] Reposting.catch_up.end         behind=[]
2026-12-30 12:32:55 [info     ] Sender._attempt.send           chat_id=-1001234567890 message_ids=[7] mode=forward route=news target=-1009876543210
2026-12-30 12:32:55 [info     ] Reposting._put.skip            chat_id=-1001234567890 message_ids=[8] route=news rule='skip_tags #ad'
```

| Line | What happened |
| --- | --- |
| `_serve.ready` | It started. `routes` gives the number of chats each route reads. New posts wait behind the posts it catches up. |
| `Reposting.catch_up.end` | Everything posted while it was stopped is queued, except in a chat new to a target, which gets only its newest [`initial_posts`](configuration.md#how-initial_posts-counts) posts. The new posts that waited go out after those. `behind` lists the chats it could not read. |
| `Sender._attempt.send` | A post went to a target, with `mode=forward` or `mode=copy` (always `copy` for a chat that restricts forwarding). An album is one post, so one line. |
| `Reposting._put.skip` | A route left a post out, with the `rule` that did it. A target only this route sends to does not get the post. |
| `Reposting.follow.change` | A folder change took effect. `added` lists the chats whose posts now go to a target they did not go to before, `removed` those whose posts stopped going to one. |

`kurigram` logs its own lines too, such as a reconnect.

### When something goes wrong

| Line | What happened |
| --- | --- |
| `Sender._deliver.retry` | Telegram asked it to wait `seconds` before the next post to a target (`FLOOD_WAIT`, or slow mode in a group), or a send lost the connection and waits 10 seconds. |
| `Sender._attempt.lost` | A send timed out or lost the connection. The post is sent again as it was in 10 seconds. |
| `Sender._attempt.error` | A target refused a post, or a post could not be sent at all. |
| `Sender._deliver.drop` | It was stopped while a target waited, so that post goes there at the next start, unless the connection was lost while one of its messages was out: it may have arrived, so it is not sent again. |
| `Sender._deliver.drop_partial` | It was stopped while a target waited, halfway through a post sent as several messages. The rest never go out. |
| `Reposting.catch_up.error` | A chat could not be read at start, or when a folder change added it. |
| `Reposting._take.error` | A new album could not be read, or was deleted. Its next item, if one is left, tries again. |
| `FolderWatch._reread.error` | The folders, or the account's chats after a folder change, could not be read. |
| `reread_routes.missing` | After a folder change, some chats of `sources.chats` or `targets` were not found. |
| `_fetched.error` | The whole of a long rich message could not be read, so the filters, the replacements and `rich` used only the first part Telegram sent. |
| `read_limits.fall_back` | Telegram did not give the caption or text limit named by `key`, so it takes `value`. |

The `.error` lines and `Sender._attempt.lost` also print the traceback, except a `_fetched.error` where Telegram answered without the message.

??? note "More on each line"
    | Line | More |
    | --- | --- |
    | `Sender._attempt.lost` | The retry logs `Sender._deliver.retry`. |
    | `Sender._deliver.retry` | That target's posts wait, and the other targets still get theirs. The post is sent again after the wait. Of a post sent in several sends, such as an album and then a long text, only the sends not done yet go out (`sent` counts the sends done, an album being one). |
    | `Sender._deliver.drop` | A post that lost the connection while one of its messages was out may have arrived, so it is left out. |
    | `Sender._deliver.drop_partial` | Its first `sent` sends are there, an album being one send. |
    | `Reposting.catch_up.error` | Its new posts are still sent. What it posted while stopped is sent at the next start. For a chat new to a target, the note below says what that start sends. |
    | `FolderWatch._reread.error` | It keeps reading the chats it read, and tries again at the next change or the next timed read. |
    | `reread_routes.missing` | `chat_ids` lists them, and the rest are still read. The account left them, or one got a post while its chats were read, which leaves it out of that read. If the line comes back at the next change, check that you are still in the chat. |
    | `read_limits.fall_back` | `read_limits.error` comes before it when Telegram could not be asked, and prints the traceback. |

    A chat new to a target, at start or when a folder change added it, may fail to be read then (`Reposting.catch_up.error`). If the read failed before it found the post to start after, the chat counts as never read there, and at the next start that target gets only the newest `initial_posts` posts of that moment, so posts made in between can be missed. If that post was found but the posts to send could not be read, the next start sends every post after it that target has not handled yet, which can be more than `initial_posts`.

??? note "Why `Sender._attempt.error` comes"
    | Cause | Who misses the post |
    | --- | --- |
    | A target refused it: you cannot write there, or the send timed out or lost the connection six times | That target, though a post lost while it was on its way may have arrived. The other targets still get it. |
    | A post `replace_*` changed, or one of a chat that restricts forwarding, has media that cannot be sent as a new message | Every target whose route changes it, or every target for a chat that restricts forwarding. |
    | The file of a post from a chat that restricts forwarding could not be downloaded or uploaded for a target | That target. |
