# Mira

**Your free AI helper for posting reels and YouTube videos regularly.**

Mira finds fresh AI and tech news, checks the facts, writes your script, and
edits the video you record. Then it gets everything ready to post on Instagram
and YouTube. You stay in charge: Mira asks for your approval at every step and
never posts anything without your yes.

- **Six agents, one job each:** trends, topic picking, fact-checking, script, video editing, posting
- **Your face, your voice:** you record, Mira cuts the pauses, evens the sound and adds captions
- **Facts you can trust:** every line in a script is tied to a real source
- **₹0 a month:** only free tools and free tiers
- **Safe by design:** no keys in the code, your original video is never changed

Mira follows the Project Atlas engineering blueprint: six agents, a central
orchestrator, SQLite on your laptop, and a human approval step (G1 to G5)
before every important move.

## How it works

| Step | Who | What happens | Your approval |
|---|---|---|---|
| 1 | Agent 1, Trend Research | Reads Google News, arXiv and (optional) YouTube for fresh AI news | |
| 2 | Agent 2, Topic Intelligence | Scores and merges them into a short list | **G1:** you pick the topic |
| 3 | Agent 3, Research & Fact-Checking | Reads the sources and writes a fact sheet, each fact tied to its source | **G2:** you approve the facts |
| 4 | Agent 4, Scriptwriting | Writes a reel or YouTube script using only those facts | **G3:** you approve the script |
| 5 | You | Record yourself reading the script | |
| 6 | Agent 5, Video Production | Edits your recording: cuts pauses, evens the sound, adds captions, makes the reel or YouTube size | **G4:** you watch and approve |
| 7 | Agent 6, SEO & Publishing | Writes title, caption and hashtags, then posts or makes an upload folder | **G5:** you confirm each platform |

The **Central Orchestrator** (`mira/orchestrator.py`) moves work between agents,
wraps every handoff in the blueprint's message envelope, enforces the approval
steps, and stops at a daily limit so Mira stays inside the free tiers.

Your original recording is never changed. Every approval is saved with the exact
version it applies to. If a post's result is unclear, Mira marks it "unknown"
and never retries by itself.

## Free tools used

| Need | Tool | Free limit (checked 18 Dec 2026) |
|---|---|---|
| Writing and checking | Google Gemini API, free tier | Limits shown in Google AI Studio. Free-tier prompts may be used by Google to improve its products. |
| Trends | Google News RSS, arXiv API | Free |
| YouTube trends (optional) | YouTube Data API v3 | 10,000 units a day |
| Video editing | FFmpeg | Free, runs on your laptop |
| Captions | Your script, or faster-whisper if you install it | Free, runs on your laptop |
| YouTube posting | YouTube Data API v3 | 100 uploads a day |
| Instagram posting | Instagram Graph API | 100 posts a day, needs a Creator or Business account |
| Daily topics in the cloud | GitHub Actions | Free for public repos |

## Setup on your laptop (Windows)

1. Install **Python 3.10 or newer** from https://www.python.org/downloads/ (tick "Add to PATH").
2. Install **FFmpeg** from https://ffmpeg.org/download.html and make sure `ffmpeg -version` works in a new terminal.
3. Get the code:
   ```powershell
   git clone https://github.com/Flute22/Mira.git
   cd mira
   ```
4. Get a free Gemini API key at https://aistudio.google.com/apikey.
5. Copy `.env.example` to `.env` and paste the key after `GEMINI_API_KEY=`.
   `.env` is in `.gitignore`, so it never goes to GitHub.
6. Check everything works:
   ```powershell
   python -m pip install -r requirements.txt
   python -m pytest
   ```

Your choices (topic area, language, video length, hashtags, which platforms,
YouTube privacy, daily limit) live in `mira.settings.json`. It holds no secrets.

## Making a video

```powershell
python -m mira discover                 # Agents 1 and 2: get today's topics
python -m mira pick 3                   # G1: pick topic 3
python -m mira research 3               # Agent 3: fact sheet
python -m mira approve dossier 1        # G2
python -m mira script 1 --format reel   # Agent 4: script (or --format youtube)
python -m mira approve script 1         # G3, then record yourself reading it
python -m mira edit 1 "C:\Videos\take1.mp4"   # Agent 5: edit your recording
python -m mira approve video 1          # G4, after you watch output\...mp4
python -m mira package 1 instagram      # Agent 6: folder to upload by hand
python -m mira publish 1 instagram --yes  # Agent 6: post it (G5)
```

Use `python -m mira show script 1` to read anything again, and `reject` instead
of `approve` to say no.

## Daily topics while your laptop is off

`.github/workflows/discover.yml` runs every morning at 8:00 AM IST on GitHub.
It saves the topic list in `shortlists/` (readable on your phone on GitHub).
To use it on your laptop:

```powershell
git pull
python -m mira import shortlists\<file>.json
```

To turn it on, open the repo on GitHub, go to **Settings > Secrets and variables
> Actions**, and add `GEMINI_API_KEY` (and `YOUTUBE_API_KEY` if you have one).

## Posting for you (optional)

Mira posts to **Instagram** only for now. YouTube is built in but switched off:
when your channel is ready, add `"youtube"` to `platforms` in `mira.settings.json`.

Until you add the keys below, use `python -m mira package` and upload by hand.

- **YouTube:** create an OAuth client in Google Cloud with the YouTube Data API v3
  turned on, then put `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` and
  `YOUTUBE_REFRESH_TOKEN` in `.env`. New videos go up as **private** unless you
  change `youtube_privacy` in `mira.settings.json`.
- **Instagram:** needs a Creator or Business account linked to a Facebook Page and a
  Meta app using Facebook Login for Business. Put `IG_USER_ID` and `IG_ACCESS_TOKEN`
  in `.env`.

## What has been tested

- All six agents and the orchestrator run end to end in the automatic tests, with a
  fake Gemini and a generated test video: approval steps block skipping ahead,
  topics without a real source are dropped, facts must tie to a source, scripts
  can only use checked facts, pauses are cut, the reel comes out at 1080x1920, the
  original file stays the same, and an unclear upload is never retried.
- **Not tested yet:** real Gemini answers, live Google News and arXiv feeds, and real
  posting to YouTube and Instagram. These need your keys and accounts.

## Project layout

```
mira/
  orchestrator.py        Central Orchestrator
  store.py               SQLite state, approvals G1-G5, message log, daily limits
  agents/agent1_trend_research.py
  agents/agent2_topic_intelligence.py
  agents/agent3_research_factcheck.py
  agents/agent4_scriptwriting.py
  agents/agent5_video_production.py
  agents/agent6_seo_publishing.py
  cli.py                 Commands
tests/                   Automatic tests
mira.settings.json       Your choices (no secrets)
.env.example             List of secrets to fill in .env
```

Handoff payloads are a lighter first version (`mira-lite-0.1`) of the blueprint's
schemas. The message envelope itself follows blueprint v1.0, so the full schemas
can be added later without a redesign.
