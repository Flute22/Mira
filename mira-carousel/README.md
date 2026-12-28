# Mira carousel kit

For the main account (Khushal Sinhmar) only. Not for Soulnity.

    pip install jinja2 playwright
    playwright install chromium

To add this kit to Mira, give `MASTER-PROMPT.md` to Claude Code in the Mira folder.

How one carousel is made:

0. `prompt.choose_topic(found, posted)` gives the prompt that picks the topic. Check its facts before going on.
1. `prompt.build(topic, research, posted)` gives the full prompt. Send it to the AI model.
2. Save its JSON reply as `carousel.json`.
3. Run `python render.py carousel.json --out slides`.
4. Exit code 1? Send `prompt.fix(errors)` back to the model in the same chat and try again, 3 times at most.
   Still failing: skip this topic and take the next one. Never post slides from a failed run.

| File | Job |
|---|---|
| `MASTER-PROMPT.md` | one-time setup steps for Claude Code |
| `STYLE-GUIDE.md` | the look: colours, fonts, layouts, drawings |
| `topic-prompt.md` | how Mira chooses the next topic |
| `topics.json` | ideas to start from; add your own any time |
| `prompt.md` | the full instructions for the model |
| `prompt.py` | fills in topic, facts, past posts and the drawing list |
| `checks.py` | word limits, structure, and safety of new drawings |
| `render.py` | makes the 1080 x 1350 PNG slides |
| `samples/` | 11 finished carousels; the prompt shows the model 3 of them, a different mix for each topic |
| `samples/images/` | the finished slides of all 11 samples, for people to look at; the code does not need them |
| `samples/SOURCES.md` | where the facts in the samples came from |
| `themes.json`, `templates/`, `illustrations/`, `fonts/` | the look |

New drawings are checked by code (safe, right colours, right size) and then added to `illustrations/` and its `index.json`
by themselves. On GitHub scheduled runs, commit that folder after each run or new drawings are lost.
To remove one, delete its `.svg` and its line in `index.json`.

Fonts are under the SIL Open Font License (see `fonts/`).
