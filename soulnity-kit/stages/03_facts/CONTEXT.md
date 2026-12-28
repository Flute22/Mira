# 03_facts - check the facts

One job: collect the few facts today's posts need, each found on 2 different websites.

## Inputs
- Working (this run): `topic.md` in the day folder, and today's row in the running book's `book.md`
- Reference (every run): `../../_shared/truth-and-rights.md`
- Example: `../../samples/day/facts.md`

## Process
1. `day.py make` does this. It reads the Wikipedia page and up to 3 pages from other websites that the article cites.
2. Gemini writes facts. Mira's line check (`carousel.check`) and her number and quote check (`lessons.invented`) test each fact on each page.
3. A fact found on fewer than 2 websites is dropped.

## Outputs
- `days/YYYY-MM-DD/facts.md`

## Check
`day.py` stops that post when fewer than 3 facts are left.
