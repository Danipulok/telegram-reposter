# Explain a post

```sh
telegram-reposter explain ~/reposter/config.yaml https://t.me/channel/123
```

It tells why a post went to a target or did not. It logs in as `run` does and sends nothing.

## Use it

1. Stop `run`.
2. In Telegram, open the post's menu and copy its link.
3. Run the command above with that link.

!!! warning "Stop `run` first"
    Both use the same session file. While `run` holds it, `explain` stops with a one-line message.

??? note "A post of an album"
    A link to one item of an album explains the whole album.

## Read the output

It prints one paragraph for each target that a route reading the post's chat sends to:

```text
to -2001, route 'news': sends it anew:
    Big deal #ad
    Today only
  route 'ads' leaves it out by skip_tags #ad
  delivery: sent
```

| Line | What it says |
| --- | --- |
| `to -2001, route 'news': ...` | The route that decides this target, and what it does with the post. |
| The indented text under it | The text it sends. |
| `route 'ads' leaves it out by skip_tags #ad` | Another route to the same target that leaves the post out, with its rule. One line for each such route. |
| `delivery: sent` | Where the post stands in that target. |

## What the route does

The first line ends with one of these. It says what the config does now, which may differ from what it did when `run` handled the post.

| It says | Meaning |
| --- | --- |
| `leaves it out by skip_tags #ad` | A rule leaves the post out. The rule is named. |
| `forwards it` | It forwards the post. |
| `copies it as it is` | It copies the post with no change. |
| `sends it anew:` | It sends the post as a new message. The text it sends follows. |
| `sends it anew as a rich message:` | A rich message (a post built of blocks) that a route with `rich: whole` changes. The words of its blocks follow. |
| `cannot send it: ...` | It cannot send the post. The reason follows. |

??? note "An album, a long text, several signatures"
    - An album shows its texts as `item 1:`, `item 2:` and so on.
    - The text is shown before a long text is cut into several messages.
    - With a `template` that has several `signatures`, the text shows one of them, picked at random.

## Where the post stands

The `delivery:` line is one of these:

| `delivery:` | Meaning |
| --- | --- |
| `sent`, `failed`, `skipped` | `run` handled it there and never sends it there again. |
| `sending` | `run` started a send and never recorded its end, as when it stopped in the middle. The post may be missing, may have arrived, or may have arrived only in part. It is never sent there again. |
| `not handled yet` | As things stand now, `run` sends it there at its next start or while it runs, unless a rule leaves it out or it cannot be sent. |
| `never handled, and no start will read it: this target read the chat past it` | `run` read the chat past this post for this target and kept no record of it, so it never sends it there. |
| `not handled yet, but as things stand this target's first start skips ...` | `run` has not read the chat for this target yet. Its first start gets only the newest [`initial_posts`](configuration.md#how-initial_posts-counts) posts, and this one is not among them now. |

??? note "Why a post lands in `never handled`"
    - Most often the target's first start skipped it, as [`initial_posts`](configuration.md#how-initial_posts-counts) says.
    - An album `run` could not read at the time lands here too, once a later post of its chat was handled for that target. That logs `Reposting._take.error`.

??? note "When `not handled yet` can change"
    - For a target whose first start is still to come, posts that arrive before that start can push this one out of the newest `initial_posts`.
    - For `this target's first start skips`: with `initial_posts` above 0, if newer posts are deleted before that start, this one can move back among the newest `initial_posts`, and then `run` sends it.
