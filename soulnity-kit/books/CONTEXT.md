# books - one folder per book

Each folder is a short lowercase name with one `book.md`, made by `day.py book`. The status line drives everything:

| status | meaning |
|---|---|
| `running` | the series that is being posted now; only one at a time |
| `next` | Khushal named it, it waits |
| `done` | finished |

`day.py plan` reads these files, closes a finished run, starts the waiting book and says when to ask Khushal for the next book (from the day before the last one).
