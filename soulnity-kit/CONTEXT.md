# Soulnity - how a day is made

Find it, check it, write it, paint it, post it.

| Step | Job | When |
|---|---|---|
| `stages/01_book` | plan a 10-day book run and make the review post | once per book |
| `stages/02_topic` | pick today's philosophy or history topic | daily |
| `stages/03_facts` | collect facts with 2 sources each | daily |
| `stages/04_write` | write the reels and the carousel | daily |
| `stages/05_make` | paint, record and build the files | daily |
| `stages/06_publish` | post to Soulnity and write the log | daily |

A book run is 11 days: day 0 is one simple book review post, then 10 days with a reel and a carousel about the book. The topic reel comes every day.

One break from the usual layout, on purpose: the daily work of every step goes into one folder, `days/YYYY-MM-DD/`, not into each step's own `output/`. A day is easier to open, check and post that way. `_tools/day.py` runs steps 02 to 05 with `make` and step 06 with `send`.
