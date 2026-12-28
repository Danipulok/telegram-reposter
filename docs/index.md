---
hide:
  - navigation
  - toc
---

<!-- pyml disable-next-line md041 -->
<div class="hero" markdown>

# telegram-reposter

--8<-- "README.md:intro"

[Install](install.md){ .md-button .md-button--primary }
[Set up](setup.md){ .md-button }

</div>

## Start in three steps

<div class="grid cards" markdown>

- :lucide-download:{ .lg } **1. [Install](install.md)**

    ---

    With `uv`, or [with Docker](docker.md), which has its own steps.

- :lucide-settings:{ .lg } **2. [Set up](setup.md)**

    ---

    The chats to read and the chats to send to.

- :lucide-play:{ .lg } **3. [Run](run.md)**

    ---

    Log in once, then leave it running.

</div>

## What it does not do yet

| Case | What happens |
| --- | --- |
| Telegram leaves posts out of its updates after a long disconnect | They are not fetched back. A restart fetches them only until the target moves past them in that chat. A later post sent there, failed, or left out by a filter moves it past them, unless that chat could not be read at start. |
| A target group is in slow mode | It does not take albums: each album sent there logs `Sender._attempt.error`. |
| A target refused a post | The post is not tried again there. |

??? note "A send that timed out is tried again"
    A post whose send timed out or lost the connection is sent again 10 seconds after the try gave up, six tries at most. Inside each try, `kurigram` already retries for up to about three minutes. Telegram keeps only the first copy of a message it gets twice, so these tries never make it arrive twice. A power cut can still undo the last few records, and those posts are sent again, as [What it remembers](run.md#what-it-remembers) says.
