# books - one folder per book

Each folder is a short lowercase name with one `book.md`, made by `day.py book`. The status line drives everything:

| status | meaning |
|---|---|
| `running` | the series that is being posted now; only one at a time |
| `next` | Mira picked it or Khushal named it, it waits |
| `done` | finished |

`day.py plan` reads these files, closes a finished run, starts the waiting book and says when the next book is needed (from the day before the last one). `wanted.json` holds books Khushal named, planned before any that Mira picks. `choosing.json` counts how often Mira looked for one today, at most twice.
