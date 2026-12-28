# 01_book - plan a book run

One job: turn the book Mira picked, or one Khushal named, into a checked 10-day plan, and make one review post before it starts.

## Inputs
- Working (this run): the book name, from Khushal or from `day.py choose`
- Reference (every run): `../../_shared/storytelling.md`
- Reference (every run): `../../_shared/truth-and-rights.md`

## Process
1. Mira picks: `python soulnity-kit/_tools/day.py choose`. The GitHub run does this by itself. For a book Khushal named, run `python soulnity-kit/_tools/day.py book "Title by Author"` (add `--start 2027-01-04` to choose the review day).
2. It reads the book's Wikipedia page and pages from other websites that the article cites, asks Gemini for 14 ideas, and keeps the first 10 that Mira's line check finds in those pages.
   A book without a Wikipedia page needs `--pages` with real pages from at least two websites, like the author's free edition and the thinker's own site, and `--review-pages` with the ones about the book itself. They are kept in book.md.
3. If another book is running, the new one waits as `next` and starts by itself when that run is over.
4. On day 0 the review post is made by Mira's own book review code, in the design she already uses. Do not redesign it.

## Outputs
- `books/<short-name>/book.md`

## Check
The plan has 10 checked ideas. Khushal may change any line in the table by hand; keep the `|` signs.
