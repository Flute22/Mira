# 04_write - write the posts

One job: write today's reels and carousel as JSON, using only checked facts.

## Inputs
- Working (this run): `facts.md` in the day folder
- Reference (every run): `../../_shared/writing.md`
- Reference (every run): `../../_shared/storytelling.md`
- Reference for a reel: `../../_shared/reel-guide.md`
- Reference for the carousel: `../../_shared/carousel-guide.md`
- Reference for pictures: `../../_shared/picture-guide.md`
- Example: `../../samples/day/book-reel.json`, `../../samples/day/topic-reel.json`, `../../samples/day/book-carousel.json`

## Process
1. `day.py make` sends these files to Gemini through Mira's gateway, one post at a time, with the one example of that kind.
2. Small picture mistakes (a thing outside the page) are repaired in code.
3. `_tools/check.py` and Mira's line check read the answer. Problems go back to Gemini, 3 tries at most.

To change how posts sound or look, change the guides, not the code.

## Outputs
- `book-reel.json`, `book-carousel.json`, `topic-reel.json` in the day folder

## Check
`_tools/check.py` passes, and every line with a fact number says no more than that fact.
