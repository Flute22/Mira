# 03_facts - check the facts

One job: collect the few facts today's posts need, found on 2 different websites where possible.

## Inputs
- Working (this run): `topic.md` in the day folder, and today's row in the running book's `book.md`
- Reference (every run): `../../_shared/truth-and-rights.md`
- Example: `../../samples/day/facts.md`

## Process
1. `day.py make` does this. It reads the Wikipedia page and up to 3 pages from other websites that the article cites.
2. Gemini writes facts. Mira's line check (`carousel.check`) and her number and quote check (`lessons.invented`) test each fact on each page.
3. Facts found on 2 websites come first. For a book, facts found on one of its pages fill the list up: the book itself is the best proof of what it says. A topic needs 2 websites; one good page is used only when all 3 topics failed. A fact found on no page is always dropped.

## Outputs
- `days/YYYY-MM-DD/facts.md`

## Check
With fewer than 3 facts, a backup post is used (see 04_write).
