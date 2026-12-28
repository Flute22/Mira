# Pictures - how to choose and build one

Soulnity looks like ink lines with watercolour on paper: one quiet subject, lots of empty space, warm colours. Our own program draws it. You choose the things and where they stand.

## Build a picture
```json
{"seed": 8, "items": [
  {"prop": "wash", "x": 540, "y": 960, "size": 1.25, "color": "3f5d8c"},
  {"prop": "moon", "x": 740, "y": 620, "size": 1},
  {"prop": "ground", "x": 540, "y": 1170, "size": 1},
  {"prop": "person_sitting", "x": 520, "y": 1160, "size": 1.6}
]}
```
- The page is 1080 wide and 1350 high. Keep everything between x 30 and 1050 and y 230 and 1200.
- `x`, `y` is where the BOTTOM MIDDLE of the thing stands. A thing 200 high at size 1.5 reaches 300 up from y.
- Items are drawn in order: far things first, near things last.
- `size` 0.2 to 3. `flip: true` turns it around. `color` is optional, 6 hex digits, soft and earthy.
- `seed` is any number; a new number gives new brush marks.

## Make it good
1. Ask: which one object carries this line? Paint that, big (size 1.5 to 2.4). Add 1 to 4 small helpers.
2. Things standing on the ground share almost the same y, from 1120 to 1170. Put `ground` first.
3. A `wash` behind gives the mood: dark blue `3f5d8c` for night, grey `a7aeb8` for noise, sand `d9c49a` for old times, rose `d9a08a` for pain. Leave it out when there is a sun or hills.
4. Moon and stars go only on a dark wash.
5. Leave at least a third of the page empty. 3 to 8 things are enough.
6. To seat a person on books, use the top of the stack: stack y minus 184 times its size.
7. Look at two of the pictures in `samples/art/` with their JSON next to them before your first one. Do not reuse them as they are more than once a month.

If nothing fits, choose an object from daily life that means the same thing. Do not describe a new thing: only the names below work.

## Everything you can draw (width x height at size 1)

**Sky and land**
- `wash` 760x560 a soft patch of colour behind things: sky, mood, night (use a dark blue)
- `sun` 240x240 day, a new start, evening
- `moon` 170x170 night, quiet, being alone (put it over a dark wash)
- `stars` 620x340 small stars, only over a dark wash
- `cloud` 260x90 a passing thought, weather, distance
- `rain` 420x300 a hard time, sadness
- `birds` 150x90 freedom, morning, letting go
- `mountains` 860x300 a big goal, something hard, far away
- `hills` 880x150 soft land for things to stand on
- `ground` 760x40 the shadow that things stand on; put it first
- `river` 900x300 time passing, calm, change; boats go on it
- `path` 260x380 a journey, a choice, step by step

**Plants**
- `tree` 420x520 patience, growing slowly, shade, a teacher's place
- `leaf_branch` 420x240 a quiet corner; hangs in from the right side, use flip for the left
- `lotus` 230x130 a clean mind in a messy place
- `grass` 120x40 a small touch at the foot of things
- `falling_leaves` 420x360 change, endings, letting go
- `flower_pot` 130x170 care, small daily work

**Places**
- `temple` 130x260 old India, faith, history
- `stupa` 300x210 Buddhism, stillness
- `greek_temple` 360x230 Greece and Rome, the Stoics, Socrates
- `roman_tent` 260x190 war, a camp, writing far from home
- `ghat` 600x270 an old river town, Banaras, many lives in one place
- `city` 560x300 modern life, noise, everyone busy
- `door` 200x300 a choice, a new start; light comes out of it
- `steps` 320x230 progress, one thing at a time; goes up to the right
- `window` 240x300 looking out, hope, the world outside
- `bridge` 420x150 connection, moving from one state to another
- `shelf` 400x330 a home library, reading for years

**Books, writing, light**
- `books_row` 260x140 a list of books, a reading habit
- `book_stack` 300x190 reading a lot; people can sit on it (top is at 184)
- `open_book` 460x170 knowledge, the main idea; things can stand on it or rise from it (page fold is at 0,-125)
- `closed_book` 180x230 one book, the book of the series; shown from the front
- `scroll` 300x130 old texts, scriptures, palm leaf pages tied with a cloth
- `inkpot` 150x190 writing, a diary, notes to yourself
- `paper` 200x250 a letter, one page, a note to self
- `diya` 140x130 light, prayer, learning, hope
- `candle` 70x190 a late night, one small light, time running out
- `lantern` 70x120 finding your way in the dark

**Things**
- `clock` 190x200 time, a deadline, a day
- `hourglass` 120x210 a short life, time running out
- `phone` 120x220 the noise of today, scrolling, messages
- `cup` 140x140 a pause, chai, a slow morning
- `pot` 110x100 an empty or full mind, old daily life
- `bowl` 150x80 a monk's bowl, having enough
- `key` 200x80 an answer, a way in
- `balance` 260x240 fairness, a choice, two sides
- `mirror` 150x230 knowing yourself, being honest
- `crown` 170x100 power, fame, ego
- `arrow` 320x40 a problem that hurts now, pain, a wound
- `bed` 340x150 morning, tiredness, not wanting to get up
- `chair` 120x210 someone is missing, waiting, a seat for thinking
- `umbrella` 240x250 protection, staying calm in bad weather
- `boat` 420x170 a journey, letting the river carry you; people can sit in it (deck is at 80)

**People (small, no clear faces)**
- `person_sitting` 180x240 someone thinking or looking out, seen from behind; can sit on books, steps, land
- `girl_reading` 200x230 reading calmly, seen from the side; can sit in the boat, on books, on land
- `walker` 110x230 a traveller or seeker with a stick, seen from behind
- `monk` 190x210 meditation, the Buddha's students, being still; seen from the front, no face
- `robed_man` 130x260 a teacher, philosopher or king standing, seen from behind
- `phone_person` 190x220 a young person bent over a phone, tired of scrolling; seen from the side
- `crowd` 520x170 other people, opinions, society
