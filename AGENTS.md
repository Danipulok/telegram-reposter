# Agents

## Review findings

- Fix a finding only when a real user of the tool can run into it. A rare case, such as an error path deep inside `kurigram`, a tool version older than the README asks for or an input nobody writes, is declined with one line saying why.
- Ask the repository owner before a fix that takes more than about ten lines for a rare case, or that replaces anything inside `kurigram`.
- Why: fixing every finding of ten review rounds added about 190 lines to `cli.py` and about 140 to `reposting.py`, mostly four patches of `kurigram` internals for failures that almost never happen.
