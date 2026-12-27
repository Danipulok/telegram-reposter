# telegram-reposter

Forward new Telegram posts into other chats from your own account.

You list the chats to read and the chats to send to. While `telegram-reposter run` is running, every new post in the chats it reads is forwarded to those chats, from your account, as if you pressed "Forward" yourself. Each start first sends what those chats posted while it was stopped. A route can send copies instead, with no "Forwarded from" header, change words in them and add your own signature.

## What it does not do yet

- Posts Telegram leaves out of its updates after a long disconnect are not fetched back, and a restart does not bring them back once a later post of that chat was sent.
- A target group in slow mode does not take albums: each album sent there logs `Sender._attempt.error`.
- A post a target refused is not tried again there. One whose send timed out or lost the connection is sent again as it was 10 seconds after the try gave up, six tries at most, and `kurigram` already retries inside each try for up to about three minutes; Telegram keeps only the first copy of a message it gets twice, so it never arrives twice. After the sixth try it is not tried again.

## Install

You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and [`git`](https://git-scm.com/downloads), which `uv` uses to fetch the code.

```sh
uv tool install --python 3.14 --exclude-newer "7 days" git+https://github.com/Danipulok/telegram-reposter
```

To update it to the newest version, run `uv tool upgrade telegram-reposter`; to remove it, run `uv tool uninstall telegram-reposter`. Neither touches your config, session file or `<session>.deliveries.sqlite`.

## Set up

1. Register an app at <https://my.telegram.org/apps> and note its `api_id` and `api_hash`.
2. Put them in the environment; every start needs them, not only the first. If Telegram answers `The api_id/api_hash combination is invalid`, copy the two values again and start again:

   ```sh
   export TELEGRAM_API_ID='your api_id'
   export TELEGRAM_API_HASH='your api_hash'
   ```

3. Copy [`config.example.yaml`](https://github.com/Danipulok/telegram-reposter/blob/main/config.example.yaml) to a folder of its own and edit it:

   ```sh
   mkdir -p ~/reposter
   curl -o ~/reposter/config.yaml https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/config.example.yaml
   ```

   - `session`: a name of letters, digits, `_` or `-`; the login is kept in `<session>.session` beside the config. Keep that file private: it is your logged-in account.
   - `postgres`: leave it out to keep the deliveries in a file beside the config; see [Keep the deliveries on a PostgreSQL server](#keep-the-deliveries-on-a-postgresql-server).
   - `routes`: each route has a `name`, `sources`, `targets` and, if you want, a `mode`, `initial_posts`, the filters, the replacements and the template below. The `name` is your label for the route, shown in the logs.
   - `sources.chats`: ids of the chats to read: channels, groups, private chats. `sources.folders`: names of your chat folders, written exactly as Telegram shows them, capital letters included; every chat added to them one by one is read, except one you have left. A folder that picks chats by type or excludes some (muted, read, archived) makes it refuse to start, and so does a name no folder has or two folders share.
   - `targets`: chat ids every new post goes to, unless a filter below leaves it out.
   - `mode`: `forward` (the default) keeps the "Forwarded from" header; `copy` sends the post as your own message, with the same text, formatting, media and album. A chat that restricts forwarding ("Restrict saving content") cannot be forwarded from, so its posts are always sent as copies: each photo, video or file is downloaded into a temporary folder, uploaded again, and the folder is removed right after. A post of such a chat with other media, such as a poll, a location or a paid photo, is not sent and logs `Sender._attempt.error`. This works for channels and groups; Telegram does not mark the posts of a private chat with the setting on, so the reposter forwards them as usual, and Telegram refuses each forward, logged as `Sender._attempt.error`.
   - `initial_posts`: how many of a chat's newest posts a target gets the first time the route sends that chat there, `0` by default; an album counts as one post, and so does a post a filter leaves out, so fewer may arrive. From then on the target gets every post of the chat no filter leaves out, also those made while it was stopped. A chat taken out of every route sending to a target, or a target taken out, starts over this way when it is put back.
   - `skip_tags`: hashtags whose posts the route leaves out, in any case: `skip_tags: [ad]` leaves out a post tagged `#ad` or `#AD`, but not `#adventure`. Write a tag without the `#`, or in quotes (`'#ad'`): in YAML a `#` starts a comment.
   - `skip_patterns`: [Python regular expressions](https://docs.python.org/3/library/re.html#regular-expression-syntax); a post whose text or caption one of them finds is left out. Case counts unless the pattern starts with `(?i)`.
   - `skip_link_patterns`: the same, searched in the address of each link of the post, the ones shown as text included. The links of the buttons under a post are not searched.
   - `only_patterns`: the same, but the route sends only a post whose text or caption one of them finds.
   - `replace_words`: words to change in each copy, written as `old: new`, such as `replace_words: {'@their_channel': '@my_channel'}`. Each word is found as written, capital letters included.
   - `replace_patterns`: the same with regular expressions, `pattern: replacement`; the replacement may name a group of the pattern, as `\1` or `\g<name>`, and an empty one removes what the pattern finds: `replace_patterns: {'(?m)^Source: .*\n?': ''}` removes each line starting with `Source:` and a space.
   - `template`: what each copy looks like around its own text, in [Telegram's HTML](https://core.telegram.org/bots/api#html-style) (`<b>`, `<i>`, `<a href="...">` and the rest); a spoiler is written `<tg-spoiler>`, since `<span class="tg-spoiler">` is not supported, and it or a mistyped tag is dropped with its formatting. Write a template holding `\n` in double quotes, since YAML keeps `\n` as two characters in single ones. `template.text` must hold `{text}`, the post's own text with its formatting, and may hold `{signature}`, `{origin}` and `{author}`:
     - `{signature}`: one of `template.signatures`, picked at random for each copy, so two targets may get different ones, such as `signatures: ['<b>My channel</b>', '<i>My channel</i>, every day']`.
     - `{origin}`: for a post forwarded into the chat, where it came from, written as `template.origin`, `"\n\n↓ from {chat}"` by default; `{chat}` is the channel, linked to its post, or the user, mentioned, or the name of a group or a hidden user. A post that was not forwarded gets nothing.
     - `{author}`: in a group, who wrote the post, written as `template.author`, `"<b>{name}</b>\n"` by default; a channel post gets nothing.

   A filter reads the whole post: the captions of every item of an album. It does not read a rich message (a post built of blocks, such as headings and lists), so `skip_*` sends one and `only_patterns` leaves it out. A post left out stays left out: loosening a filter later does not send it. Put a pattern in single quotes, so YAML keeps its `\` as it is: `skip_patterns: ['\bsale\b']`.

   The two `replace_*` keys and `template` need `mode: copy`. The words go first, then the patterns, each in the order of the config, and each is found in the whole text or caption, across bold and links. What you replace keeps the formatting around it: a replaced word in bold stays bold, and formatting that covered only a removed part goes with it. A post they change is sent as a new message, an album as a new album, so it loses the buttons under it and, on an account without Telegram Premium, its custom emoji. A post whose media cannot be sent that way, such as paid media, is not sent and logs `Sender._attempt.error`. A caption that grows past what Telegram allows under media (1024 characters, 4096 with Telegram Premium) goes out as a message right after the media, an album's after the album; a text past the message limit (4096, 8192 with Premium) goes out as several messages one after another, cut at a line break, else at a space, each piece keeping its formatting. It reads these limits from Telegram at start; one Telegram does not give is 1024 for a caption (4096 with Premium) and 4096 for a text. A post they do not change is copied as it is. The filters read the text before the replacements.

   The template goes on after the replacements, on the first item of an album that has a caption, or the first item when none has. Spaces and line breaks at the start and the end of what it makes are dropped, as Telegram drops them. A link the template puts before `{text}` comes first in the text, so Telegram builds the link preview from it rather than from the post's own link. A post the template adds nothing to is copied as it is. A post the template cannot be sent with is copied without it: a poll, a location, a contact, a rich message, any media but a photo, a video, a file (voice messages, music and GIFs included) or a link preview. A template `{name}` it does not know, a `{name}` inside a link's address, where nothing fills it, an unclosed tag, or `{signature}` without `signatures` makes it refuse to start. A `tg://user` link is refused too, since it names a user your account may never have met; `{origin}` mentions a user through the post itself.

   Settings many routes share are written once:

   - `defaults`: route keys every route starts from, such as `defaults: {skip_tags: [ad]}`.
   - `presets`: named sets of route keys, such as `presets: {rewrite: {mode: copy, replace_words: {'@their_channel': '@my_channel'}}}`. A route takes them with `use: [rewrite, signed]`, in that order, after `defaults`; the route's own keys come last. A preset named twice in one `use` is refused.
   - `each`: one entry for several routes that differ only in a few keys, usually their chats. `name: hub` with `each: {anime: {...}, games: {...}}` makes the routes `hub-anime` and `hub-games`; each key's own keys go on last, after the route's.
   - `chats`: names for chat ids, read by nothing: write `news: &news -1001234567890` there, and `*news` in a route then stands for the id.

   A later layer changes an earlier one key by key inside `sources`, `template`, `replace_words` and `replace_patterns`, so a preset's `template.signatures` keeps the `template.text` of `defaults`. Any other value, a list included, replaces the earlier one whole: a route's `skip_tags: [ad]` drops a preset's `skip_tags: [promo]`. `null` takes back a mapping an earlier layer set: `template: null` sends without the preset's template. A list is emptied with `[]`, and a `null` over a list or a value is refused, so a `skip_tags: #ad` whose `#` YAML reads as a comment never drops a filter in silence. `defaults`, a preset and an `each` key may hold every route key but `name`, `use` and `each`. An error in such a route names the entry by its place in the file, the route and the layer that set the wrong key: `routes.3 (hub-games).targets.1: Input should be a valid integer, unable to parse string as an integer (set by each.games)`.

   Each of `sources.chats`, `sources.folders` and `targets` is a list, so one value still goes in square brackets: `targets: [-1009876543210]`.

   Put a name in quotes when it looks like a number, a yes or no, or nothing (`session: "2024"`): YAML reads `2024`, `1.5`, `yes` or `null` as one of those, not as text.

   A chat is never both read and sent to: a source chat that is also a target of any route is skipped. Two routes reading one chat and sharing a target send it the post once, the way the first listed route that does not leave it out sends it (forward or copy). The automatic forward Telegram makes of a channel post into its discussion group is not sent: read the channel itself for its posts.

   A chat id is the number Telegram gives the chat, such as `-1001234567890` for a channel. Open the chat at <https://web.telegram.org/a/> and the id is the part of the address after `#`. Copy it without the `#`: in YAML a `#` starts a comment, so the config fails to load.

   Your account must be a member of every source group and channel, have a chat open with every source person or bot, and be allowed to post in every target. An id of a chat the account has none with makes it refuse to start; a target it cannot post to logs `Sender._attempt.error` at the first post. A route left with no chat to read, because its chats are all targets or its folders hold only targets or chats the account left, makes it refuse to start too; a route left so while it runs reads nothing until a chat is added to its folders.

   The first line of `config.example.yaml` points your editor at the config's [JSON Schema](https://github.com/Danipulok/telegram-reposter/blob/main/schema/config.schema.json): with a YAML plugin built on `yaml-language-server`, such as Red Hat's YAML extension for VS Code, the editor completes each key and marks a wrong one as you type. For a config you made before, copy that line to its top. It checks `defaults`, each preset and each route on its own, so a route that ends up with no `targets` once its presets are added, or with `sources`, `replace_words` or `replace_patterns` set to `null` and filled by no other layer, looks fine there, and the reposter refuses it at start.

## Check a config

```sh
telegram-reposter check ~/reposter/config.yaml
```

It reads the config the way `run` does, but logs in to nothing and needs no `TELEGRAM_API_ID` or `TELEGRAM_API_HASH`. If the file is fine, it prints its path and `no problems, 2 routes` and exits with status 0. Otherwise it prints each problem on its own line, as `run` does, and exits with status 1. Whether each chat and folder exists, and whether your account can read it or post to it, is checked only by `run`, since that needs a login.

## Run

```sh
telegram-reposter run ~/reposter/config.yaml
```

The first start prints the banner of `kurigram`, the Telegram library it uses, then asks for your phone number (`Enter phone number or bot token:`; type it as `+` and the country code, never a bot token, then `y` to confirm it), the login code Telegram sends you, an email and the code sent to it if Telegram asks for one, and your two-step verification password if you set one, so run it once in a terminal; Ctrl+C at one of these prompts takes effect after Enter. Later starts reuse the session file and need no terminal.

It runs until you stop it with Ctrl+C, or with `SIGTERM` as a service manager does; either still sends the posts already received before it exits, except the posts of a target Telegram asked it to wait for, or whose send lost the connection: those are sent at the next start, and `Sender._deliver.drop` is logged for each. The post that lost the connection while one of its messages was out is the one exception: that message may have arrived, so the post is left out. A post sent as several messages that was halfway out when the wait came is not sent again, so its last messages are missing, and `Sender._deliver.drop_partial` is logged. A post of a chat that restricts forwarding has its files downloaded and uploaded again before it is sent, which can take long for large videos; a second Ctrl+C stops once the parts of the file already on their way are sent, without waiting for the rest. A stop before `Reposting.catch_up.end` leaves the rest of what came while it was stopped, and the new posts waiting behind it, for the next start, except in a chat it had not read before this start: what came there meanwhile may be left out, as `initial_posts` says. Folders are read again each time Telegram reports a change to them, and every 10 minutes, since a report missed while the connection was down never comes again. The account's chats are read again only when the chats of a folder changed, or a chat in one is not read yet, such as one the account left. A chat added to a folder then gets its newest `initial_posts` posts at each target it did not go to before, as a new chat does at start, and the new posts of every chat wait behind them; a chat taken out stops going to a target once no folder or `sources.chats` of a route sending there lists it. If a folder is renamed, deleted or turned into one that picks chats by type, every chat stays read as before and `FolderWatch._reread.error` is logged. Run only one `telegram-reposter` per session file: a second one on the same file stops with `the session or deliveries file of <config> is locked by another telegram-reposter or another program; stop it first`.

It keeps which post went to which target, and how far it read each chat for each target, in `<session>.deliveries.sqlite` beside the config, or on a PostgreSQL server as [below](#keep-the-deliveries-on-a-postgresql-server) says, so a post is sent to a target once, also across a restart. Stop it first, then delete that file, and the `-wal` and `-shm` files beside it if there are any, or drop the schema on the server (`DROP SCHEMA "<session>" CASCADE;`), to forget both: each chat is then read as new at the next start, as `initial_posts` says, and a post Telegram hands over again after that is sent again.

It logs these events, and `kurigram` logs its own lines, such as a reconnect, with the time:

- `read_limits.fall_back`: Telegram did not give the caption or text limit named by `key`, so it takes `value`. `read_limits.error` comes before it when Telegram could not be asked, and prints the traceback.
- `_serve.ready`: it started, with the number of chats each route reads. New posts wait until `Reposting.catch_up.end`.
- `Reposting.catch_up.error`: a chat could not be read at start, or when a folder change added it; its new posts are still sent, and what it posted while stopped is sent at the next start, unless it was never read before. A chat whose newest posts could not be read when a folder change added it to a target counts as never read there, so at the next start that target gets only its newest `initial_posts` posts. This one also prints the traceback.
- `Reposting.catch_up.end`: everything posted while it was stopped is queued, and the new posts that waited go out after it; `behind` lists the chats it could not read.
- `Reposting.follow.change`: a folder change took effect; `added` lists the chats whose posts now go to a target they did not go to before, `removed` those whose posts stopped going to one.
- `reread_routes.missing`: after a folder change, the account's chats were read and `chat_ids` lists those of `sources.chats` or `targets` not found among them; the rest are still read. The account left them, or one got a post while its chats were read, which leaves it out of that read; if the line comes back at the next change, check that you are still in the chat.
- `FolderWatch._reread.error`: the folders, or the account's chats after a folder change, could not be read, so it keeps reading the chats it read, and tries again at the next change or the next timed read. This one also prints the traceback.
- `Reposting._put.skip`: a route left a post out, with the `rule` that did it, such as `skip_tags #ad`. A target only this route sends to does not get the post.
- `Sender._attempt.send`: a post went to a target, with `mode=forward` or `mode=copy` (always `copy` for a chat that restricts forwarding); an album is one post, so it logs one line.
- `Sender._deliver.retry`: Telegram asked it to wait `seconds` before the next post to a target (`FLOOD_WAIT`, or slow mode in a group); that target's posts wait, the other targets still get theirs, and the post is sent again after the wait; of a post sent as several messages, only those not sent yet (`sent` says how many went out).
- `Sender._deliver.drop`: it was stopped while a target waited, so that post goes there at the next start; one that lost the connection while one of its messages was out may have arrived, so it is left out.
- `Sender._deliver.drop_partial`: it was stopped while a target waited halfway through a post sent as several messages; the first `sent` of them are there, the rest never go out.
- `Sender._attempt.lost`: a send timed out or lost the connection, and the post is sent again as it was in 10 seconds, with `Sender._deliver.retry`. This one also prints the traceback.
- `Sender._attempt.error`: a target refused a post (you cannot write there, or the send timed out or lost the connection six times), and the other targets still get it; or a post `replace_*` changed, or one of a chat that restricts forwarding, has media that cannot be sent as a new message, and no target gets it; or the file of a post from such a chat could not be downloaded or uploaded for a target, and that target does not get it. This one also prints the traceback.
- `Reposting._take.error`: a new album could not be read, or was deleted, and its next item tries again. This one also prints the traceback.

## Keep the deliveries on a PostgreSQL server

Keep the deliveries on a PostgreSQL server instead of the file beside the config when you want to back them up with a server you already run, or read them with SQL. The login stays in `<session>.session` beside the config either way, so keep that file. To set it up:

1. Install it with the `postgres` extra, which adds the `psycopg` driver. Run this over the install above; it keeps your config, session file and deliveries:

   ```sh
   uv tool install --python 3.14 --exclude-newer "7 days" 'telegram-reposter[postgres] @ git+https://github.com/Danipulok/telegram-reposter'
   ```

2. Put the server in the config as a [connection string](https://www.postgresql.org/docs/current/libpq-connect.html#LIBPQ-CONNSTRING). Keep the password out of the config, in a [password file](https://www.postgresql.org/docs/current/libpq-pgpass.html) or in `PGPASSWORD`, which the driver reads. [Run as a service](#run-as-a-service) does not see your shell's `PGPASSWORD`, so for the service use the password file, which it reads since it runs as you:

   ```yaml
   postgres: postgresql://reposter@db.example.com/reposter?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt
   ```

   The two settings at the end make it refuse to connect without TLS and check the server's certificate against the certificate authorities in that file, so nobody between you and a server on another machine can pose as it. That is the system's list of authorities on Debian and Ubuntu, and on macOS it is `/etc/ssl/cert.pem`. `sslrootcert=system` fails here, since the driver the extra installs brings its own OpenSSL, which does not read the system's list. A server whose certificate comes from your own authority takes the path of that authority's certificate instead, and a server on the same machine needs neither ([SSL support](https://www.postgresql.org/docs/current/libpq-ssl.html#LIBPQ-SSL-PROTECTION)).

   Connect to the server itself or to a pooler in session mode, not to a pooler in transaction mode such as PgBouncer's `pool_mode = transaction`: the lock below holds for a whole connection, which [such a pooler does not keep](https://www.pgbouncer.org/features.html). `check` does not read this value; `run` and `explain` do, and stop with one line if it is no connection string.

It keeps two tables in a schema named after `session`:

- `deliveries`: one row per post and target, with `chat_id`, `message_id`, `target_id` and `status`, one of `sending`, `sent`, `failed` or `skipped`, as the `delivery:` line of [Explain a post](#explain-a-post) describes them.
- `cursors`: one row per chat and target, with `chat_id`, `target_id` and `message_id`, the newest post read in that chat for that target.

It creates the schema at the first start, so the server user needs the right to create a schema in that database (`GRANT CREATE ON DATABASE reposter TO reposter;`), unless the schema already exists and the server user owns it. A schema of that name made by another user, or a table in it that another user owns, stops it with one line, so it never reads a history it did not write; to hand one over, stop every `run` on that schema first, so none is left holding a post it can no longer record, then run these as a superuser, such as `postgres`, since its tables keep their owner when the schema changes hands and a plain owner may give an object only to a role it belongs to:

```sql
ALTER SCHEMA "<session>" OWNER TO reposter;
ALTER TABLE "<session>".deliveries OWNER TO reposter;
ALTER TABLE "<session>".cursors OWNER TO reposter;
```

The start checks only who owns the schema and its tables: a superuser, a role that is a member of `reposter`, and any other role granted a right on a table can still change what it sends, the last through a trigger too. After a handover, check all three in `psql`:

- `\dp "<session>".*` lists the rights on the tables: each line other than `reposter=` names a role with a grant, and a line starting with `=` is a grant to every role, `PUBLIC`.
- `SELECT member::regrole FROM pg_auth_members WHERE roleid = 'reposter'::regrole;` lists the members of `reposter`, which `\dp` does not show.
- `\d "<session>".*` lists a trigger under `Triggers:`.

Then take back what you find, writing `PUBLIC` for the `=` line:

```sql
REVOKE ALL ON ALL TABLES IN SCHEMA "<session>" FROM <role>;
REVOKE reposter FROM <member>;
DROP TRIGGER <trigger> ON "<session>".deliveries;
```

Each account on one server needs its own `session` name, of at most 63 bytes, the longest schema name the server keeps by default: a second start on a schema already in use stops with `another telegram-reposter uses the PostgreSQL schema '<session>'`. A run whose machine dropped off the network frees its schema within about two minutes on a direct connection to a server that [supports `tcp_user_timeout`](https://www.postgresql.org/docs/current/runtime-config-connection.html#GUC-TCP-USER-TIMEOUT), such as one on Linux; on a Windows server, a machine lost while a reply is on its way holds the schema until the server's system gives up on the connection. Behind a pooler, the pooler's own keepalive decides when. A new `session` name starts an empty schema; to keep what the old one knew, stop it, rename `<session>.session` beside the config to the new name so it needs no new login, and rename the schema too, in double quotes:

```sql
ALTER SCHEMA "old-name" RENAME TO "new-name";
```

A switch from SQLite starts empty too: nothing moves over from `<session>.deliveries.sqlite`, so each chat is read as new at the next start, as `initial_posts` says. To go back to the file, stop it, take the `postgres` key out of the config, and delete `<session>.deliveries.sqlite` with the `-wal` and `-shm` files beside it if there are any, since the old file still holds how far each chat was read when PostgreSQL took over and would send again every post sent since. Nothing moves back from the server either, so each chat is then read as new, as `initial_posts` says: with `0` the posts that came while it was stopped are left out, and above `0` the newest posts are sent again, even those PostgreSQL already sent. A server it cannot reach, or a connection lost while it runs, stops it with one line starting with `PostgreSQL:`; it does not reconnect, and the next start reads again what it had not recorded. A query that runs more than a minute, or waits that long on a lock another session holds, such as an `ALTER TABLE` left open in `psql`, stops it the same way.

## Explain a post

```sh
telegram-reposter explain ~/reposter/config.yaml https://t.me/channel/123
```

Stop `run` first: both use the same session file, and `explain` stops with a one-line message while `run` holds it. Copy the link from the post's menu in Telegram; a link to one item of an album explains the whole album. It logs in as `run` does and sends nothing. For each target a route reading the post's chat sends to, it prints a paragraph such as:

```text
to -2001, route 'news': sends it anew:
    Big deal #ad
    Today only
  route 'ads' leaves it out by skip_tags #ad
  delivery: sent
```

The first line names the route that decides the target and what it does: leaves the post out by a rule such as `skip_tags #ad`, forwards it, copies it as it is, sends it anew with the text it sends (`item 1:`, `item 2:` for an album, before a long text is cut into several messages), sends it anew as plain text, without its rich content, for a rich message (a post built of blocks) whose text the route changes, or cannot send it, with why. With a `template` that has several `signatures`, the text shows one of them picked at random. Each other route to that target that leaves the post out follows, with its rule. The `delivery:` line says where the post stands in that target:

- `sent`, `failed`, `skipped`, or `sending`: `run` handled it, and never sends it there again. `sending` means a send was started and its end never recorded, as when `run` stopped in the middle of it: the post may not have reached the target, may have arrived, or may have arrived only in part.
- `not handled yet`: as things stand now, `run` sends it there at its next start, or while it runs, unless a rule leaves it out or it cannot be sent. For a target whose first start is still to come, posts that arrive before that start can push this one out of the newest `initial_posts`.
- `never handled, and no start will read it: this target read the chat past it`: `run` read the chat past this post for the target and kept no record of it, so it never sends it there. Most often the target's first start skipped it, as `initial_posts` says; an album `run` could not read at the time, which logs `Reposting._take.error`, lands here too.
- `not handled yet, but as things stand this target's first start skips ...`: `run` has not read the chat for this target yet, and its first start gets only the newest `initial_posts` posts, which this one is not among now. With `initial_posts` above 0, if newer posts are deleted before that start, this one can move back among the newest `initial_posts`, and then `run` sends it.

## Run as a service

[`docs/service`](https://github.com/Danipulok/telegram-reposter/blob/main/docs/service/README.md) holds a systemd user unit that runs `run` in the background on Linux, one copy per config, and says how to set it up.

## Run in Docker

You need [Docker](https://docs.docker.com/get-started/get-docker/) with Compose. Make a folder of its own, with a `data` folder in it, and download `compose.yaml` there:

```sh
mkdir -p ~/reposter-docker/data
cd ~/reposter-docker
curl -O https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/compose.yaml
```

Put your config in `data/config.yaml`, set up as [Set up](#set-up) says; the session file and `<session>.deliveries.sqlite` are kept beside it. On Linux, first write your account's ids into a file named `.env` beside `compose.yaml`, so the reposter can write into `data`; without them, an account whose id is not 1000 sees `sqlite3.OperationalError: unable to open database file` at the first start:

```sh
echo "REPOSTER_USER=$(id -u):$(id -g)" >> .env
```

Then add the `api_id` and `api_hash` of your app to `.env`, and keep it private:

```text
TELEGRAM_API_ID=your api_id
TELEGRAM_API_HASH=your api_hash
```

Log in once in a terminal, then start it in the background:

```sh
docker compose run --rm reposter
docker compose up -d
```

The first command builds the image from the newest code on `main`, then asks for the login as [Run](#run) says; once it logs `Reposting.catch_up.end`, stop it with Ctrl+C. The second runs it in the background, and starts it again after a crash or a reboot. `docker compose logs -f` shows its log, and `docker compose stop` stops it, giving it 90 seconds to send the posts it already received. The other commands run the same way, from inside `data`: `docker compose run --rm reposter check config.yaml`.

To run a release or a branch instead of `main`, add `REPOSTER_REF=<its name>` to `.env`. To update it, or to start the code `REPOSTER_REF` names, build the image again and restart it: `docker compose up -d --build`.

The image comes with the `postgres` extra, so [Keep the deliveries on a PostgreSQL server](#keep-the-deliveries-on-a-postgresql-server) needs no install step there. The container does not see your shell's `PGPASSWORD` or your home folder, so put the password in a [password file](https://www.postgresql.org/docs/current/libpq-pgpass.html) in `data`, readable only by you, and name it in the connection string: `postgres: postgresql://reposter@db.example.com/reposter?passfile=/data/pgpass&sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt`.

## Develop

You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and [`just`](https://just.systems/man/en/packages.html).

```sh
just install
just ci
```

`just schema` writes `schema/config.schema.json` again after a change to the config's keys; the tests fail while it is out of date.

`just bench` measures how long the reposter's own code takes over one new post, without the network. On every pull request [CodSpeed](https://codspeed.io) runs the same measurements and reports how much faster or slower it got.

`just links` checks every link in the Markdown files; it needs [`lychee`](https://github.com/lycheeverse/lychee#installation).

## License

Copyright (c) 2026-present Danipulok.

`telegram-reposter` is licensed under the [GNU Affero General Public License, version 3 or later](https://github.com/Danipulok/telegram-reposter/blob/main/LICENSE). You can use, change and share it. If you give a copy to others, changed or not, or let others use a changed copy over a network, you must share its source under the same license.
