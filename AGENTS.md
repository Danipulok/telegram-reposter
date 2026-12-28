# Agents

## Review findings

- Fix a finding only when a real user of the tool can run into it. A rare case, such as an error path deep inside `kurigram`, a tool version older than the README asks for or an input nobody writes, is declined with one line saying why.
- Ask the repository owner before a fix that takes more than about ten lines for a rare case, or that replaces anything inside `kurigram`.
- Why: fixing every finding of ten review rounds added about 190 lines to `cli.py` and about 140 to `reposting.py`, mostly four patches of `kurigram` internals for failures that almost never happen.

## Docs pages

- A page about one command opens with an example (a command, a config) and says what it does in one or two short sentences; a paragraph holds one topic in a few short sentences.
- Rare cases (a stop mid-send, a lost connection, an error path) go into a folded `??? note` box under the line they qualify; a list of keys or log lines is a table.
- Text sits next to the example or table it explains.
- A menu path is written with arrows (`"Settings" → "Advanced"`); install, update and remove each get a short section of their own; the home page opens with a large title and the start steps as cards.
- No machine phrasing such as "not only" or "not just".
- Why: the owner refused pages written as walls of long sentences, which nobody reads.
