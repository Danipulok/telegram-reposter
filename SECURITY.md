# Security policy

## Supported versions

Fixes land on `main`, since there is no release yet. Check that the problem still happens on the newest `main` before you report it.

## What counts as a vulnerability

`telegram-reposter` logs in as your Telegram account, and the `<session>.session` file beside your config is that login. Report as a vulnerability:

- any way the session file, the `api_hash` or a login code leaves your machine or lands in a log;
- any way a post reaches a chat your config does not name as a target.

A filter that lets a post through, such as a `skip_patterns` that misses an ad, is a normal bug: report it with the bug form, where other users can find it.

## Reporting

Report privately through [GitHub private vulnerability reporting](https://github.com/Danipulok/telegram-reposter/security/advisories/new), not in a public issue. Include the config with its chat ids and credentials replaced, and the steps that reproduce it. Never send your session file.

If that page does not open, open a bug report that says only that you need a private contact, with no details: write `private contact` in each required field. You will get a contact in reply.
