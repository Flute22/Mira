# _tools - the programs

`day.py` runs everything, from the Mira folder: `book`, `plan`, `make`, `send`. It uses Mira's Gemini gateway, page reader, line check, review design and Instagram code.

The single tools, run from this folder:

| Command | Does |
|---|---|
| `python _tools/status.py` | says what is due today |
| `python _tools/check.py post.json --facts facts.md` | checks the words, facts and pictures |
| `python _tools/carousel.py post.json folder` | carousel or single post to JPG |
| `python _tools/reel.py post.json video.mp4` | reel with voice and music |
| `python _tools/scene.py picture.json out.png` | one picture; `--list` shows everything it can draw |
| `python _tools/voice.py --setup` | downloads the free voice once |
| `python _tools/links.py` | checks that all links in this workspace work |

`paint.py` draws ink and watercolour, `props.py` holds the things, `themes.json` the colours. To add a new thing, copy the shape of one in `props.py`, keep the size line at its top, and add its name to `_shared/picture-guide.md`.
