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
2. Small slips (tags, a few words too many, odd signs, pictures, fact numbers) are repaired in code. Word limits may run over by a third.
3. `_tools/check.py` and Mira's line check read the answer. Bigger problems go back to Gemini once.
4. What is still wrong is cut, and a checked fact, word for word, takes its place. An unproven line is never posted.
5. If that fails too, a backup goes out: a post written on an earlier day that never went up, or a plain one from checked facts.
6. Soulnity asks Gemini 30 times a day at most (`AI_A_DAY` in day.py), because the main account's 8 AM post uses the same key.

To change how posts sound or look, change the guides, not the code.

## Outputs
- `book-reel.json`, `book-carousel.json`, `topic-reel.json` in the day folder

## Check
`_tools/check.py` passes, and every line with a fact number says no more than the facts.
