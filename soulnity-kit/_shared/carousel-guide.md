# Carousels and single posts - how to write one

A carousel is a file like `samples/day/book-carousel.json`. A single post is like `samples/day/post.json`.

## Steps
1. Write the one idea in a sentence. Every slide must serve it.
2. The idea decides the length: 4 or 5 slides for a small one, 6 or 7 for most, 9 at most. Never pad.
3. First slide: a hook of 3 to 5 words, 30 characters at most. It fits on one or two short lines, never more. Last slide: the idea in one line, plus "save this" in some form.
4. Teach one thing per slide. Use an example from the book, then one from today.
5. Read only the titles in order. They should tell the whole idea.
6. Paint only when a picture helps. At least one slide in the middle has words only, so the reader can rest.

## Layouts

| layout | fields and word limits | use it for |
|---|---|---|
| `cover` | title 5, sub 5, art | the first slide |
| `idea` | title 8, body 28, art | one idea with a picture |
| `text` | title 9, body 36 | an explanation |
| `list` | title 8, items (3 to 5, up to 9 words each) | steps, things to try |
| `quote` | quote 24, source 9 | the thinker's own words, with a fact number that proves them |
| `end` | title 10, sub 9, art | the last slide |

A single post has `title` (10), `sub` (10), `fact` and `art`: one thought, one picture. Every slide except cover and end needs a `fact`. The colours come from the month: cream, then sage, then night.
