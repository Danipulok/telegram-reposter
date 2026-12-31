# telegram-reposter

![telegram-reposter: a post from a channel you read goes to your channel, with the "#ad" post skipped, words replaced and your signature added](https://raw.githubusercontent.com/Danipulok/telegram-reposter/main/docs/assets/banner.png)

<!-- --8<-- [start:intro] -->
Forward new Telegram posts into other chats from your own account.

You list the chats to read and the chats to send to. While `telegram-reposter run` is running, every new post in the chats it reads is forwarded to those chats, from your account, as if you pressed "Forward" yourself. Each start first sends what those chats posted while it was stopped. A route can send copies instead, with no "Forwarded from" header, change words in them and add your own signature.
<!-- --8<-- [end:intro] -->

## Documentation

Everything about it is on <https://danipulok.github.io/telegram-reposter/>:

- [Install](https://danipulok.github.io/telegram-reposter/install/) it, update it or remove it.
- [Set it up](https://danipulok.github.io/telegram-reposter/setup/): the chats to read and send to, and how to check a config.
- [Run](https://danipulok.github.io/telegram-reposter/run/) it, and what it logs.
- [Configuration](https://danipulok.github.io/telegram-reposter/configuration/): every key, the filters, the replacements and the template.
- [Explain a post](https://danipulok.github.io/telegram-reposter/explain/): why a post went to a target or did not.
- [Run it as a service](https://danipulok.github.io/telegram-reposter/service/) on Linux.
- [Run it in Docker](https://danipulok.github.io/telegram-reposter/docker/).
- [Keep the deliveries on PostgreSQL](https://danipulok.github.io/telegram-reposter/postgres/).
- [Contribute](https://danipulok.github.io/telegram-reposter/contributing/).
- [What it does not do yet](https://danipulok.github.io/telegram-reposter/#what-it-does-not-do-yet).

## Set up

Every config key is explained on the [Configuration](https://danipulok.github.io/telegram-reposter/configuration/) page.

## License

Copyright (c) 2026-present Danipulok.

`telegram-reposter` is licensed under the [GNU Affero General Public License, version 3 or later](https://github.com/Danipulok/telegram-reposter/blob/main/LICENSE). You can use, change and share it. If you give a copy to others, changed or not, or let others use a changed copy over a network, you must share its source under the same license.
