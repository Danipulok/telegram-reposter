# Set up

## 1. Get an app key

1. Register an app at <https://my.telegram.org/apps>.
2. Put its `api_id` and `api_hash` in the environment:

    ```sh
    export TELEGRAM_API_ID='your api_id'
    export TELEGRAM_API_HASH='your api_hash'
    ```

!!! info "Every start reads them"
    Keep them in your shell profile, or in the service that runs it.

??? failure "Telegram answers `The api_id/api_hash combination is invalid`"
    Copy the two values again and start again.

## 2. Write a config

Make its folder with `mkdir -p ~/reposter`, then start from the smallest config that works:

```yaml title="~/reposter/config.yaml"
session: main
routes:
  - name: news
    sources:
      chats: [-1001234567890]
    targets: [-1009876543210]
```

It forwards every new post of `-1001234567890` into `-1009876543210`. Put your own chat ids in their place: [Find a chat id](#find-a-chat-id) shows how.

??? example "Start from the full example instead"
    ```sh
    mkdir -p ~/reposter
    curl -o ~/reposter/config.yaml https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/config.example.yaml
    ```

    Replace its chat ids, routes and signatures with your own. Every key is on [Configuration](configuration.md).

### Find a chat id

=== "Telegram Desktop"

    1. "Settings" → "Advanced" → "Experimental settings" → "Show Peer IDs in Profile".
    2. Open the chat's profile: `id: 1234567890` sits under its description. A click copies it.
    3. For a channel or a supergroup, put `-100` in front: `-1001234567890`. For a basic group, put only `-`: `-1234567890`.

=== "Telegram Web"

    1. Open the chat at <https://web.telegram.org/a/>.
    2. The address ends with the id: `https://web.telegram.org/a/#-1001234567890`.
    3. Copy it without the `#`, or the config fails to load.

## 3. Check it

```sh
telegram-reposter check ~/reposter/config.yaml
```

| Config | Prints | Exit status |
| --- | --- | --- |
| Good | `<path>: no problems, 1 route` | 0 |
| Bad | each problem on its own line | 1 |

!!! info "What `check` cannot see"
    It does not log in, so it needs no `TELEGRAM_API_ID` or `TELEGRAM_API_HASH`. It cannot see whether a chat or folder exists, or whether your account can read it or post to it. `run` checks at start that your account has each chat and folder, but not whether it may post to a target: each post to such a target fails with `Sender._attempt.error` and is not sent there again.
