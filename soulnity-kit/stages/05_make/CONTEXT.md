# 05_make - paint and record

One job: turn the JSON files into finished pictures and videos.

## Inputs
- Working (this run): the JSON files in the day folder

## Process
1. `python soulnity-kit/_tools/day.py make` writes the day and paints what is due now. `make --all` paints the whole day at once, to look at it.
2. The helper programs get no keys. The colour is Mira's month colour: December cream, January sage, February night.

## Outputs
- `book-reel.mp4`, `book-carousel/01.jpg` and so on, `topic-reel.mp4`, and a cover picture for each reel

## Check
Every program ended with code 0. During the test days, Khushal looks at everything.
