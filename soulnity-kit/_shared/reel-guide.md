# Reels - how to write one

A reel is a file like `samples/day/topic-reel.json`. The program does the rest: it speaks the lines, draws each picture in ink, lets the colour soak in, shows the words as they are spoken, adds soft music and ends with all pictures together.

## Steps
1. Choose the shape from storytelling.md and say the idea in one sentence.
2. Write 5 to 10 spoken lines, 55 to 125 words in total. That is 25 to 60 seconds.
3. Give each line a picture. 4 to 9 pictures in all. Use `"same"` when the next line belongs to the same moment.
4. Write the end line: one question or one short thought. It is spoken over the collage.
5. Write the cover title for the profile page: a hook of 3 to 5 words, 30 characters at most, on one or two short lines.

## Fields

| Field | Rule |
|---|---|
| `type`, `about` | `"reel"`, and `"book"` or `"topic"` |
| `slug`, `topic` | short name with dashes; topic up to 4 words |
| `cover_title` | 3 to 5 words |
| `lines` | each has `say` (line 1 up to 12 words, others up to 20), `fact`, `art` |
| `say_as` | optional: the same line spelled as it sounds, for hard names. The screen still shows `say` |
| `fact` | `"F2"`, or `["F1","F4"]`, or `"own"` when it is our own explanation |
| `art` | a picture (see picture-guide.md) or `"same"` |
| `end` | `{"say": "..."}` up to 14 words |
| `caption`, `hashtags` | see writing.md; 3 to 6 tags |

## What makes it good
- Line 1 is a claim with a picture of the thing itself.
- The picture shows what the words say at that moment, not a general mood.
- Commas and full stops are pauses. Use them.
- No line explains the picture ("here you can see").
