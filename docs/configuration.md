# Configuration

Every key of the config, with what it does. To write your first config, see [Set up](setup.md).

## Session and routes

```yaml title="config.yaml"
session: main
routes:
  - name: news
    sources:
      chats: [-1001234567890]
      folders: [News]
    targets: [-1009876543210]
    mode: copy
    initial_posts: 5
```

| Key | What it does | Default |
| --- | --- | --- |
| `session` | A name of letters, digits, `_` or `-`. The login is kept in `<session>.session` beside the config. | |
| `postgres` | A PostgreSQL server to keep the deliveries on, as [PostgreSQL](postgres.md) says. | A file beside the config |
| `routes` | The list of routes. Each has a `name`, `sources` and `targets`, and may have a `mode`, `initial_posts`, the filters, the replacements, the template and `rich` below. | |
| `name` | Your label for the route, shown in the logs. | |
| `sources.chats` | Ids of the chats to read: channels, groups, private chats. | |
| `sources.folders` | Names of your chat folders, written exactly as Telegram shows them, capital letters included. Every chat added to them one by one is read, except one you have left. | |
| `targets` | Chat ids every new post goes to, unless a filter below leaves it out. | |
| `mode` | `forward` keeps the "Forwarded from" header. `copy` sends the post as your own message, with the same text, formatting, media and album. | `forward` |
| `initial_posts` | How many of a chat's newest posts a target gets the first time the route sends that chat there. | `0` |

!!! warning "Keep `<session>.session` private"
    It is your logged-in account.

??? note "Folders that make it refuse to start"
    - A folder that picks chats by type or excludes some (muted, read, archived).
    - A name no folder has.
    - A name two folders share.

### Chats that restrict forwarding

A chat with "Restrict saving content" on cannot be forwarded from.

| Case | What happens |
| --- | --- |
| A channel or group with the setting on | Its posts are always sent as copies. Each photo, video or file is downloaded into a temporary folder and uploaded again. The folder is removed right after. |
| A post of such a chat with other media, such as a poll, a location or a paid photo, or a rich message on a route with `rich: whole` | It is not sent and logs `Sender._attempt.error`. `rich: messages` or `rich: albums` sends a rich message as ordinary messages. |
| A private chat with the setting on | Telegram does not mark its posts, so the reposter forwards them as usual. Telegram refuses each forward, logged as `Sender._attempt.error`. |

### How `initial_posts` counts

- An album counts as one post, and so does a post a filter leaves out, so fewer may arrive.
- From then on the target gets every post of the chat no filter leaves out, also those made while it was stopped, unless a post cannot be read or sent, as [When something goes wrong](run.md#when-something-goes-wrong) says.
- A chat taken out of every route sending to a target, or a target taken out, starts over this way when it is put back, whether a folder change took it out while it ran or a run went without it. A post it already got there is not sent again.

## Filters

```yaml
skip_tags: [ad]
skip_patterns: ['\bsale\b']
```

| Key | The route leaves a post out when |
| --- | --- |
| `skip_tags` | It has one of these hashtags, in any case: `[ad]` leaves out `#ad` and `#AD`, but not `#adventure`. |
| `skip_patterns` | One of these [Python regular expressions](https://docs.python.org/3/library/re.html#regular-expression-syntax) finds its text or caption. |
| `skip_link_patterns` | One of these regular expressions finds the address of one of its links, the ones shown as text included. The links of the buttons under a post are not searched; those of the buttons inside a rich message are. |
| `only_patterns` | None of these regular expressions finds its text or caption: the route sends only a post one of them finds. An empty list leaves nothing out. |

!!! tip "Quotes in YAML"
    - Write a tag without the `#`, or in quotes (`'#ad'`): in YAML a `#` starts a comment.
    - Put a pattern in single quotes, so YAML keeps its `\` as it is: `skip_patterns: ['\bsale\b']`.
    - Case counts in a pattern unless it starts with `(?i)`.

| Post | What a filter does |
| --- | --- |
| An album | Reads the whole post: the captions of every item. |
| A rich message (a post built of blocks, such as lists, tables and hidden details) | Reads every block, even of a post so long that Telegram sends only its first part; when the whole post cannot be read, only its first part, and the log says `_fetched.error`. |
| A post already left out | It stays left out: loosening a filter later does not send it. |

## Replacements

```yaml
mode: copy
replace_words: {'@their_channel': '@my_channel'}
replace_patterns: {'(?m)^Source: .*\n?': ''}
```

| Key | Written as | How it finds |
| --- | --- | --- |
| `replace_words` | `old: new` | The text as written, capital letters included, also inside a longer word: `cat` also changes `category`. To change only a whole word, use `replace_patterns` with `\b`, such as `'\bcat\b'`. |
| `replace_patterns` | `pattern: replacement` | By regular expression. The replacement may name a group of the pattern, as `\1` or `\g<name>`. An empty one removes what the pattern finds. |

The `replace_patterns` line above removes each line starting with `Source:` and a space.

!!! info "Both keys need `mode: copy`"

### In what order

1. The filters read the text first, before any replacement.
2. Then the words, in the order of the config.
3. Then the patterns, in the order of the config.

Each is found in the whole text or caption, across bold and links. What you replace keeps the formatting around it: a replaced word in bold stays bold. Formatting that covered only a removed part goes with it.

### What the post becomes

| Case | What happens |
| --- | --- |
| The replacements change nothing | The post is copied as it is. |
| They change the post | It is sent as a new message, an album as a new album. It loses the buttons under it and, on an account without Telegram Premium, its custom emoji. |
| Its media cannot be sent that way, such as paid media | It is not sent and logs `Sender._attempt.error`. |
| A caption grows past the caption limit | The caption goes out as a message right after the media, an album's after the album, cut into several messages if it is also past the message limit. |
| A text grows past the message limit | It goes out as several messages one after another, cut at a line break, else at a space. Each piece keeps its formatting. |

| Limit | Without Premium | With Telegram Premium |
| --- | --- | --- |
| Caption under media | 1024 characters | 4096 characters |
| Message text | 4096 characters | 8192 characters |

??? note "Where the limits come from"
    The reposter reads them from Telegram at start. When Telegram does not give one, it uses 1024 for a caption (4096 with Premium) and 4096 for a text.

## Template

```yaml
mode: copy
template:
  text: "{author}{text}\n\n{signature}{origin}"
  signatures: ['<b>My channel</b>', '<i>My channel</i>, every day']
```

| Key | What it does | Default |
| --- | --- | --- |
| `template.text` | What each copy looks like around its own text, in [Telegram's HTML](https://core.telegram.org/bots/api#html-style). Must hold `{text}`. | |
| `template.signatures` | The list `{signature}` picks from. | |
| `template.origin` | How `{origin}` is written. | `"\n\n↓ from {chat}"` |
| `template.author` | How `{author}` is written. | `"<b>{name}</b>\n"` |

| Placeholder | Becomes |
| --- | --- |
| `{text}` | The post's own text, with its formatting. |
| `{signature}` | One of `template.signatures`, picked at random for each copy, so two targets may get different ones. |
| `{origin}` | For a post forwarded into the chat: where it came from, written as `template.origin`. `{chat}` there is the channel, linked to its post, or the user, mentioned, or the name of a group or a hidden user. A post that was not forwarded gets nothing. |
| `{author}` | In a group: who wrote the post, written as `template.author`. A channel post gets nothing. |

!!! tip "Writing the HTML"
    - Use `<b>`, `<i>`, `<a href="...">` and the rest.
    - Write a spoiler as `<tg-spoiler>`: `<span class="tg-spoiler">` is not supported. It, or a mistyped tag, is dropped with its formatting.
    - Write a template holding `\n` in double quotes: in single ones YAML keeps `\n` as two characters.

!!! info "`template` needs `mode: copy` too"

### Where it goes

- It is added after the replacements.
- On the first item of an album that has a caption, or on the first item when none has.
- With `rich: messages` or `rich: albums`, on the first message that has words, so files and words after it come below the template. When a replacement leaves no words, on the first file.
- Spaces and line breaks at the start and the end of what it makes are dropped, as Telegram drops them.
- A link the template puts before `{text}` comes first in the text, so when the post has a link preview, Telegram builds it from that link rather than from the post's own link. A post with no preview gets none.

| Case | What happens |
| --- | --- |
| The template adds nothing to the post | The post is copied as it is. |
| A post the template cannot be sent with: a poll, a location, a contact, any media but a photo, a video, a file (voice messages, music and GIFs included) or a link preview | The post is copied without the template, unless a replacement changes it: then it goes as [What the post becomes](#what-the-post-becomes) says. |

??? note "Templates that make it refuse to start"
    - A `{name}` it does not know.
    - A `{name}` inside a link's address, where nothing fills it.
    - An unclosed tag.
    - `{signature}` without `signatures`.
    - A `tg://user` link, since it names a user your account may never have met. `{origin}` mentions a user through the post itself.

## Rich messages

```yaml
mode: copy
rich: albums
```

A rich message is a post built of blocks, such as lists, tables and hidden details. `rich: messages` or `rich: albums` sends it as ordinary messages instead.

| `rich` | What the route sends |
| --- | --- |
| `messages` | Its words as messages in their order, each photo, video or file with its caption as its own message, and each gallery as an album. Words between two files are one message. |
| `albums` | All its words in one caption over its photos and videos, ten to an album, then its other files. With no photo or video and only one other file, that file carries the words. |
| `whole`, the default | The rich message copied whole. When `replace_*` or `template` changes it, it is sent anew as the same blocks: the words replaced inside them, the template's text as a paragraph before and after them. |

In ordinary messages, headings come out bold, quotes and hidden details as quotes, code as code, and checkboxes as ☑ or ☐.

??? note "What a rich message sent as ordinary messages loses"
    A map keeps only its caption. A post with no words and no files, such as a lone map with no caption, is copied as it is. A button keeps its words, with its link on them.

    Marked, subscript and superscript text comes out plain, since ordinary messages have no such styles. A date comes out as its plain words too. An email or phone link whose words are not the address keeps only its words.

    With `messages`, a photo, video or file inside a list, quote or hidden details follows that block's words with no caption: its caption stays among the words. Photos and videos in a row there go as one album.

!!! info "`messages` and `albums` need `mode: copy` too"

??? note "What a rich message sent anew as blocks loses"
    A hashtag, cashtag, bot command, mention by username, or a link, email, phone, card number or TON wallet address Telegram found in the text goes as its plain text. Telegram refuses those in a rich message it is sent.

    Each replacement runs on every block on its own, so `^`, `$` and a pattern such as `(?s)Subscribe.*` stop at the end of that block.

    A block or button whose every word a replacement removes, such as a footer, is left out, and so is a list, list item, hidden details or quote left with no blocks inside. Telegram refuses an empty one. A table stays even when every cell is emptied, and an emptied cell keeps its place, so the cells after it keep their columns.

    The template's text keeps its bold, italic, underline, strikethrough, spoiler, code, links, mentions and custom emoji. Any other formatting, such as a quote, goes as plain text. Formatting around `{text}`, such as a quote over the whole post, does not reach the blocks.

## Shared settings

Settings many routes share are written once.

| Key | What it does | Example |
| --- | --- | --- |
| `defaults` | Route keys every route starts from. | `defaults: {skip_tags: [ad]}` |
| `presets` | Named sets of route keys. A route takes them with `use`. | `presets: {rewrite: {mode: copy, replace_words: {'@their_channel': '@my_channel'}}}` |
| `each` | One entry for several routes that differ only in a few keys, usually their chats. | `name: hub` with `each: {anime: {...}, games: {...}}` makes the routes `hub-anime` and `hub-games`. |
| `chats` | Names for chat ids, read by nothing. | `news: &news -1001234567890` there, then `*news` in a route stands for the id. |

`defaults`, a preset and an `each` key may hold every route key but `name`, `use` and `each`. A preset named twice in one `use` is refused.

### Which layer wins

A route is built in this order, each layer on top of the one before:

1. `defaults`.
2. The presets of `use`, in their order: `use: [rewrite, signed]` takes `rewrite`, then `signed`.
3. The route's own keys.
4. The `each` key's own keys.

| Later layer sets | What happens | Example |
| --- | --- | --- |
| A key inside `sources`, `template`, `replace_words` or `replace_patterns` | It changes the earlier value key by key. | A preset's `template.signatures` keeps the `template.text` of `defaults`. |
| Any other value, a list included | It replaces the earlier one whole. | A route's `skip_tags: [ad]` drops a preset's `skip_tags: [promo]`. |
| `null` over a mapping | It takes back what an earlier layer set. | `template: null` sends without the preset's template. |
| `[]` over a list | It empties the list. | `skip_tags: []` |
| `null` over a list or a value | It is refused. | So a `skip_tags: #ad`, whose `#` YAML reads as a comment, never drops a filter in silence. |

??? note "How an error names the layer"
    An error in such a route names the entry by its place in the file, the route and the layer that set the wrong key:

    ``` { .text .wrap }
    routes.3 (hub-games).targets.1: Input should be a valid integer, unable to parse string as an integer (set by each.games)
    ```

## Chat ids and access

A chat id is the number Telegram gives the chat, such as `-1001234567890` for a channel. [Find a chat id](setup.md#find-a-chat-id) says where to see it.

!!! tip "Writing ids and names in YAML"
    - `sources.chats`, `sources.folders` and `targets` are lists, so one value still goes in square brackets: `targets: [-1009876543210]`.
    - Put a name in quotes when it looks like a number, a yes or no, or nothing (`session: "2024"`). YAML reads `2024`, `1.5`, `yes` or `null` as one of those, not as text.

| Case | What happens |
| --- | --- |
| A source chat is also a target of any route | It is skipped: a chat is never both read and sent to. |
| Two routes read one chat and share a target | The target gets the post once, the way the first listed route that does not leave it out sends it (forward or copy). |
| Telegram forwards a channel post into its discussion group | That automatic forward is not sent. Read the channel itself for its posts. |

### What your account needs

- Be a member of every source group and channel.
- Have a chat open with every source person or bot.
- Be allowed to post in every target.

| Problem | What happens |
| --- | --- |
| An id of a chat the account has none with | It refuses to start. |
| A target it cannot post to | It logs `Sender._attempt.error` at the first post. |
| A route left with no chat to read, because its chats are all targets or its folders hold only targets or chats the account left | It refuses to start. |
| A route left so while it runs | It reads nothing until a chat is added to its folders. |

## Editor support

The first line of `config.example.yaml` points your editor at the config's [JSON Schema](https://github.com/Danipulok/telegram-reposter/blob/main/schema/config.schema.json). With a YAML plugin built on `yaml-language-server`, such as Red Hat's YAML extension for VS Code, the editor completes each key and marks a wrong one as you type.

For a config you made before, copy that line to its top.

??? note "What the editor cannot see"
    It checks `defaults`, each preset and each route on its own. So these look fine in the editor, and the reposter refuses them at start:

    - A route that ends up with no `targets` once its presets are added.
    - A route with `sources`, `replace_words` or `replace_patterns` set to `null` and filled by no other layer.
