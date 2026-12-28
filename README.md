# Mira

**Your free AI helper for posting reels and YouTube videos regularly.**

Mira finds fresh AI and tech news, checks the facts, writes your script, and
edits the video you record. Then it gets everything ready to post on Instagram
(and YouTube once your channel is ready). You stay in charge: Mira asks for your
approval at every step and never posts anything without your yes.

- **Six agents, one job each:** trends, topic picking, fact-checking, script, video editing, posting
- **Your face, your voice:** you record, Mira cuts the pauses, evens the sound and adds captions
- **Facts you can trust:** every line in a script is tied to an exact quote from a real source
- **₹0 a month:** only free tools and free tiers, with a hard ₹0 spending ceiling in the code
- **Safe by design:** no keys in the code, your original video is never changed, nothing posts twice

Mira follows the Project Atlas engineering blueprint (documents 01 to 27): six
agents, a central orchestrator, SQLite on your laptop, versioned handoffs checked
against the blueprint's JSON schemas, and six human approval gates (G1 to G6).

## How it works

| Step | Who | What happens | Your approval |
|---|---|---|---|
| 1 | Agent 1, Trend Research | Reads Google News, AI company blogs, Indian tech news, Hacker News, Product Hunt, arXiv, GDELT and (optional) YouTube, with Apify as a backup or by choice; keeps only AI stories; removes duplicates; scores how fast each story is growing | |
| 2 | Agent 2, Topic Intelligence | Scores each story on 10 criteria, merges duplicates, keeps a mix of subjects | **G1:** you pick one or more topics |
| 3 | Agent 3, Research & Fact-Checking | Rates every source, ties each fact to an exact quote, applies the six evidence rules, writes a 10-part fact sheet | **G2:** you approve the facts |
| 4 | Agent 4, Scriptwriting | Writes a reel or YouTube script using only approved facts, then runs script checks | **G3:** you approve the script |
| 5 | You | Record yourself reading the script, using the recording brief Mira makes | |
| 6 | Agent 5, Video Production | Cuts pauses, evens the sound, adds captions, makes the right size, runs video checks, makes thumbnails | **G4:** you watch and approve |
| 7 | Agent 6, SEO & Publishing | Writes title, caption and hashtags, checks platform rules, posts or makes an upload folder | **G5:** you confirm each platform |
| 8 | Agent 6, Analytics | Reads the post's numbers after a day and suggests one lesson | **G6:** you accept or reject the lesson |

The **Central Orchestrator** (`mira/orchestrator.py`) runs the workflow state
machine. Every handoff between agents goes through an outbox and inbox, wrapped
in the blueprint's message envelope and checked against its schema. Every step
is idempotent, so running a command twice never repeats a side effect.

## Free tools used

| Need | Tool | Free limit |
|---|---|---|
| Writing and checking | Google Gemini API, free tier | Limits shown in Google AI Studio. Free-tier prompts may be used by Google to improve its products. |
| Trends | Google News RSS, public blog and news feeds, Hacker News, Product Hunt, arXiv, GDELT | Free (Mira keeps to small daily limits) |
| YouTube trends (optional) | YouTube Data API v3 | 10,000 units a day |
| Reddit trends | Reddit's public search feed | Free, no key |
| Reddit and YouTube through Apify (optional) | Apify free plan | Small free monthly credit; Mira caps it, see below |
| Video editing | FFmpeg | Free, runs on your laptop |
| Faceless videos: voice | Microsoft Edge's online voices through `edge-tts`, or the voice built into Windows | Free, no key. `edge-tts` is not an official Microsoft API, so it can stop working; Mira then uses the Windows voice |
| Faceless videos: stock clips and pictures | Pixabay API (your existing `PIXABAY_API_KEY`), Pexels API (optional `PEXELS_API_KEY`) | Free. Pixabay: 100 requests a minute; Pexels: 200 an hour, 20,000 a month |
| Faceless videos: motion graphics | Remotion (already in `video/`) | Free for individuals and small teams |
| Captions | Your script, or faster-whisper if you install it | Free, runs on your laptop |
| Instagram posting | Instagram Graph API | Needs a Creator or Business account |
| YouTube posting (off for now) | YouTube Data API v3 | Uploads count against the same 10,000-unit daily quota |
| Daily topics in the cloud | GitHub Actions | Free for public repos |

Daily call limits for each service are in `mira.settings.json` (`daily_limits`).
When one is reached, Mira stops and tells you, so it never goes past a free tier.

## Setup on your laptop (Windows)

1. Install **Python 3.10 or newer** from https://www.python.org/downloads/ (tick "Add to PATH").
2. Install **FFmpeg** from https://ffmpeg.org/download.html and make sure `ffmpeg -version` works in a new terminal.
3. Get the code:
   ```powershell
   git clone https://github.com/Flute22/Mira.git
   cd Mira
   ```
4. Get a free Gemini API key at https://aistudio.google.com/apikey.
5. Copy `.env.example` to `.env` and paste the key after `GEMINI_API_KEY=`.
   `.env` is in `.gitignore`, so it never goes to GitHub.
6. Check everything works:
   ```powershell
   python -m pip install -r requirements.txt
   python -m pytest
   ```

Your choices (topic area, language, video length, hashtags, platforms, YouTube
privacy, approval time limits, daily limits) live in `mira.settings.json`. It
holds no secrets.

## The app (no command line)

1. Add `MIRA_APP_CODE=` and a code of your own (6 or more characters) to `.env`.
2. Double-click `Mira-App.bat`. It opens Mira in your browser and prints the address for your phone.
3. On your phone, on the same Wi-Fi, open that address and type the code.

If Windows asks about the firewall, allow **Private networks** only. The app is for your home network:
it uses plain HTTP, so don't use it on public Wi-Fi and don't forward its port on your router.

## Making a video

`mira status` always tells you the next step and the short ID to use.

```powershell
python -m mira discover                          # Agents 1 and 2: today's topics
python -m mira status                            # shows the approval ID, like 3f9a12bc
python -m mira show 3f9a12bc                     # read the topic list
python -m mira decide 3f9a12bc select --topic 2  # G1: pick topic 2 (repeat --topic for more)
python -m mira show <id>                         # read the fact sheet
python -m mira decide <id> approve               # G2 (Agent 4 then writes the script)
python -m mira decide <id> approve               # G3, then record using the brief in output\
python -m mira produce <topic-id> "C:\Videos\take1.mp4"   # Agent 5 edits your recording
python -m mira decide <id> approve               # G4, after you watch output\...mp4
python -m mira decide <id> approve               # G5: posts now (or at the time you set)
python -m mira analytics                         # a day later: numbers and a lesson (G6)
```

Other answers: `reject -m "why"`, `revise -m "what to change"`, `deeper -m "what to dig into"`
(G2), `defer` (G1). Use `--format DOCUMENTARY --seconds 480` with `select` for a YouTube-length script.

Useful commands:

| Command | What it does |
|---|---|
| `status --all` | Everything, including closed topics |
| `pause`, `resume`, `cancel` | Control one topic |
| `revoke <approval> -m "why"` | Take back an approval; cancels a post that hasn't gone out |
| `package <topic> instagram --schedule 2026-12-20T18:30:00+05:30` | New post version, for example to schedule it |
| `publish-due` | Posts approved items whose time has come (run it at that time) |
| `manual <approval>`, `manual-done <op> <url>` | Upload by hand instead, then record the link |
| `reconcile` | Checks posts whose result was unclear; never uploads twice |
| `recheck <topic>` | Checks the fact sheet's sources again before you post |
| `backup`, `restore-check` | Copies the database and tests that the copy restores |

## The intelligent editor (Agent 5)

When Mira edits your recording it now listens to what you actually said, not to the script. Everything here is free and runs on
your computer; the only network use is the optional picture search.

```powershell
python -m mira produce <topic> take1.mp4 --level balanced                 # conservative | balanced (default) | aggressive
python -m mira produce <topic> take1.mp4 --background blur --visuals      # soft background + archival/illustrative pictures
python -m mira review <topic>                                             # cuts and pictures waiting for your decision
python -m mira review-decide media <id> approve                           # or: edit <id> reject
```

| What it does | How |
|---|---|
| **Speech analysis** of the original recording: word times, confidence, sentences, pauses | faster-whisper (MIT), run locally; Silero VAD is built into it |
| **Cuts** fillers (um, uh), stutters, repeated words and restarts, false starts, abandoned sentences, long pauses | `conservative` cuts only the obvious; `balanced` also restarts and long pauses; `aggressive` tightens everything. Emphasis ("very, very") and names/numbers from your script are kept. Unsure cases stay in the video and go to `mira review` |
| **Edit decision report** | `output\...\mira_<id>_edit_decisions.json`: time, issue, suggested action, confidence, what was applied |
| **Visuals** at the spoken moment | each sentence is analysed, queries are built, and NASA, Smithsonian, the Met, Library of Congress, Europeana, Wikimedia Commons, Internet Archive and Openverse are searched in parallel. Only clearly licensed items (public domain, CC0, CC BY, CC BY-SA, with credit) are used; everything else waits in `mira review`. Archival footage and illustrative images are labelled as such; a statistic gets a generated graphic labelled "illustrative". Nothing is ever invented. Pictures keep clear of your face and the captions |
| **Authenticity and rights are separate**: who published it vs. what you may do with it | stored per picture with its source page, original URL, licence evidence and retrieval time (`a5_media_candidates`, and in the timeline file) |
| **Background** | `blur`, `subtle_blur`, `gradient`, `studio`, `image`, `video` using MediaPipe (already used for framing); falls back to your original background when the mask is not clean |
| **Audio** | hum, hiss and rumble reduced into a separate `.wav`; if the voice would change by more than 4 dB it keeps the original. Your recording is never modified |
| **Captions** from the word times: SRT, VTT, ASS (burned in), short (word-by-word) and documentary styles | if the recording could not be transcribed, captions come from the script and are flagged for review |
| **One timeline** (`mira_<id>_timeline.json`) | every cut, picture, label and caption on one clock |
| **Editorial QA** next to the technical QA | residual fillers, cuts through words, picture relevance/timing/licence/labels, covered face, caption sync and speed. A critical issue marks the video **not production-ready** (it still goes to you for review) |

Settings (environment variables or `mira.settings.json`): `MIRA_SMART_EDIT=0` turns it off, `MIRA_EDIT_LEVEL`,
`MIRA_ENHANCE_AUDIO=0`, `MIRA_BACKGROUND`, `MIRA_VISUALS=1`. Optional free keys raise rate limits; Mira works without them
(Smithsonian and Europeana use their public demo keys): `NASA_API_KEY`, `SMITHSONIAN_API_KEY`, `EUROPEANA_API_KEY`.

Install: nothing new for the editor itself (FFmpeg, numpy, OpenCV and MediaPipe are already used). Speech recognition needs
`pip install faster-whisper` (about 150 MB for the small model, downloaded on first use to the Hugging Face cache). If it is not
installed Mira looks for it in `D:\Coding\live-captions`; with none, the edit falls back to silence-based cuts and flags the captions.

## Option 2: a faceless video (no recording)

At the recording step the app now offers two options. **Option 1** is the same as before: record yourself and
upload. **Option 2, Faceless video,** needs no camera: press **Make a faceless video** and Mira

1. reads your approved script aloud with a free AI voice and notes when each word is said,
2. cuts the script into shots of about three seconds and asks Gemini (one call) what each shot should show:
   a stock clip, a photo, an illustration, an animated headline or a big counting number,
3. finds a free clip or picture for each shot on Pixabay (and Pexels, if you add its key),
4. renders a 1080x1920 reel with Remotion: slow camera moves, a warm film look with grain and dark corners,
   soft light flashes between shots, animated headlines, the fact-check source card, a progress line and
   word-by-word captions in sync with the voice. If Node or Remotion isn't set up, or the render fails, FFmpeg
   makes a simpler version (fades and slides between shots, the same captions and headlines),
5. checks it like any other video (size, sound, loudness, black frames) and asks you to watch it (G4).

Your notes on a faceless video ("more city shots at night") make a new faceless video with your notes.
**Record again** still takes you back to option 1. The post caption says that the voice is AI-generated and
names the stock sites. Command line: `python -m mira faceless <topic-id> --note "what you want to see"`.

Setup on your laptop, once:

```powershell
python -m pip install edge-tts           # the natural free voice (needs internet while it reads)
cd video
npm install                              # only if you haven't already: Remotion for the motion graphics
cd ..
```

- `PIXABAY_API_KEY` in `.env` is the one you already have. Without any stock key the video is animated text only.
- Optional: a free Pexels key from https://www.pexels.com/api/ as `PEXELS_API_KEY` in `.env` adds tall
  (phone-shaped) clips. Pexels asks that you credit it; Mira's caption does.
- Optional music: put your own royalty-free music files (mp3, m4a or wav) in `data\music\`. Mira picks one and
  plays it quietly under the voice. Without files there is no music.
- Settings in `mira.settings.json` (all optional):
  `"faceless": {"voice": "en-IN-PrabhatNeural", "rate": "+5%", "music_volume": 0.12, "renderer": "auto"}`.
  Empty `voice` picks an Indian English voice (or a Hindi one for Hindi scripts); `en-GB-RyanNeural` is a British
  one. `renderer` is `auto`, `remotion` or `ffmpeg`.

Stock clips and search results are kept in `data\stock\` (search results for 24 hours, as Pixabay asks).

## Research with Apify (optional)

Mira can use Apify to search Reddit and YouTube. You choose how:

- **`default`**: Mira uses the free sources first. Apify only steps in for Reddit or YouTube when
  that free source fails, has no key, or finds nothing.
- **`apify`**: Mira searches Reddit and YouTube with Apify straight away. News and research
  sources still use the free feeds.

Anything Apify finds is flagged: the topic's risks say "FOUND_VIA_APIFY", and the source shows as
"reddit (via Apify)" or "youtube (via Apify)". Open the original post before you rely on it.

Pick the mode in one of three places:

| Where | How |
|---|---|
| Every run | `"research_mode": "default"` or `"apify"` in `mira.settings.json` |
| One run on your laptop | `python -m mira discover --research apify` |
| One run on GitHub | Actions > daily topics > Run workflow > research: `apify` |

**Setup:** make a free Apify account, open Settings > API & Integrations in Apify Console, create an
API token, and add it as the GitHub Secret `APIFY_TOKEN` (and in `.env` as `APIFY_TOKEN=` on your laptop).
Never put it in the code. Without the token, Mira simply skips Apify.

**Staying free:** each Apify run asks for at most 8 items and tells Apify to stop at $0.04, and Mira
allows 3 Apify runs a day (`daily_limits.apify`). That's at most about $3.72 a month, inside the free
credit. Mira refuses settings that could go past $4.50 a month. If the credit runs out, Apify answers
"payment required", Mira pauses Apify for 12 hours and carries on with the free sources. A run is never
retried by itself, so it can't charge twice.

Mira uses Apify's own scrapers: `apify/reddit-scraper` and `streamers/youtube-scraper`.

## Daily topics while your laptop is off

`.github/workflows/discover.yml` runs every morning at 8:00 AM IST on GitHub.
It saves the topic list in `shortlists/` (readable on your phone on GitHub).
To use it on your laptop:

```powershell
git pull
python -m mira import shortlists\<file>.json
```

To turn it on, open the repo on GitHub, go to **Settings > Secrets and variables
> Actions**, and add `GEMINI_API_KEY` (and `YOUTUBE_API_KEY` or `APIFY_TOKEN` if you have them).

## Daily posts while your laptop is off (Mira in the cloud)

Two runs on GitHub's free runners post every day. You don't approve anything.

| | Goes to | What it is |
|---|---|---|
| **main**, 8 AM, `.github/workflows/daily-post.yml` | your main Instagram, your LinkedIn profile and your Facebook Page | one useful tech lesson |
| **soulnity**, `.github/workflows/soulnity-daily.yml` | the Soulnity Instagram only | book reel 8 AM, book carousel (or the review on day 0) 1 PM, philosophy or history reel 7 PM |

**Soulnity is made by the workspace in `soulnity-kit/`** (start at `soulnity-kit/AGENTS.md`). Mira picks a
book that was never posted, plans a 10-day run, and picks the next one before the run ends. If she finds none in two tries a
day, only the 7 PM reel goes out and she opens a GitHub issue. To name a book yourself, run this on the laptop, then commit
and push `soulnity-kit/books/`:

```powershell
python soulnity-kit/_tools/day.py book "Title by Author"
```

To stop its posts, set `auto_post` to `false` in `soulnity-kit/_shared/settings.json` and push. The older `soulnity` book
summary described below is off: `daily-post.yml` no longer starts it. Never run both, or the account gets two sets of posts.

They are two separate runs with their own records, so one failing never stops the other.

**The tech lesson** changes type every day: Monday a concept explained, Tuesday a practical workflow, Wednesday a case
study, Thursday a podcast summary, Friday business tech, Saturday a big idea from research, Sunday productivity with AI.
If today's type has no good page, another type is used (never yesterday's) and the reason is saved in `cloud/cloud.json`.
Every lesson is a clear explainer of one big idea for beginners, like "how LLMs really work". Each slide teaches one
thing and the last one is something to try today. Every post is written from one page Mira
fetched and read: official docs, engineering blogs, research pages, or a podcast that publishes its full transcript.
The sources are listed in `mira/lessons.py` (`TYPES`). Your own learning picks go in `cloud/ideas.json`: on the day of
their type, Mira looks at them first. Each needs a page with readable text on the same idea, because Mira can't read a video.
Add `"days": ["2026-12-24"]` to a pick to allow it on that date, whatever that day's type is.
LinkedIn gets the slides as one PDF people swipe through, with
its own caption.

**The new carousel (the kit in `mira-carousel/`), main account only.** With `"main_carousel": "kit"` under `cloud` in
`mira.settings.json`, `mira/kit_carousel.py` makes the main post instead of the tech lesson above. `"lessons"` keeps the
lesson. Mira picks an everyday topic with a surprise, reads official pages (`mira/kit_pages.json`, Wikipedia, and pages
Gemini names), and keeps only facts an official or trusted page says word for word or Agent 3 marked verified. Gemini
writes the slides, the kit draws them, and problems (too long, not in the facts, hard words, steps in the wrong order)
go back to it up to 3 times. After that a backup topic is used. Soulnity never uses the kit: Mira checks the account
before choosing a topic and again before posting. New drawings and `cloud/ideas-for-soulnity.json` (book and history
ideas it came across, only a list for you to read) are saved to GitHub with the record of the day.

Once on a new computer: `python -m pip install -r requirements.txt`, then `python -m playwright install chromium`. To see
one without posting, also while it is switched off (facts and problems are in `facts.txt` next to the slides):

```powershell
python -m mira cloud-daily main dry-run --kit
```

**Real photos and clips.** For each slide of both daily posts, Gemini names the real thing to show (the actual chip,
lab, person or place the page talks about). Mira searches every free source at once: Wikimedia Commons, NASA's Image
and Video Library, Openverse, the Smithsonian, the Library of Congress, the Met, Europeana and the Internet Archive.
It keeps only files it may reuse with no one looking (public domain, CC0, CC BY, CC BY-SA, checked at the source;
never a NonCommercial or NoDerivatives licence, never a repost, and never a news article's own picture). Gemini
then looks at small copies of the best few for each slide (one free call) and keeps a pick only when it really
shows the thing. Up to 2 slides can be a short real video clip (7 seconds, silent, cut with FFmpeg): Instagram gets
them as video slides; LinkedIn and Facebook get a still from the clip. Every photo and clip is credited under the
picture and in a "Pictures and clips" list at the end of each caption. A slide where nothing real fits keeps its
Pixabay line drawing, as before. A book summary keeps the book's own cover on its first slide. A search or clip that
fails never stops the post. **This is switched off for now** (Dec 26), so the slides use Pixabay drawings as before.
To switch it back on, set `"real_media": true` under `cloud` in `mira.settings.json` (the 8 AM posts) and
`"real_media": true` at the top of the same file (the laptop app and the videos). `"max_clips": 0` keeps photos but no
clips. Try it first with **preview posts** (below): a preview uses the same settings.

The same search works on your laptop: carousels you make in the app (`"real_media"` and `"real_media_clips"` at the top
of `mira.settings.json`), and the videos. In faceless, "With visuals" and cinematic videos, a moment that names a real
thing ("the James Webb Space Telescope", "Alan Turing") gets a real photo or clip first and stock fills the rest.
Videos use only public domain and CC0 files, because a video has no caption line here for a credit.

**See a post before it goes out.** On GitHub, open **Actions > preview posts > Run workflow** (on a phone, open
`https://github.com/Flute22/Mira/actions/workflows/preview.yml` in the browser). It makes today's two posts the way
the 8 AM run would, with their real photos and clips, and posts nothing: it is never given an Instagram, Facebook or
LinkedIn key, never runs the posting step, and saves no record, so tomorrow's posts don't change. After about 10
minutes, open `https://github.com/Flute22/Mira/tree/previews`: each post has a page with every slide, a link to play
each clip, and where each real photo or clip came from. Each run replaces the last preview.

**The book summary** is a book on philosophy, psychology, mindfulness, focus or human behaviour that was never posted
on either account. It is checked against the book's Wikipedia page; a book without one is skipped. It keeps the
Soulnity mark and the colour of the month (cream, sage, night). When no summary passes every check, a short review of
one of those books goes out instead: what it is about, its main idea and what critics said, only as its page says it.

**Checks.** Every line is checked against the page and cut if the page doesn't say it. A number or quotation that isn't
on the page is always cut. All text comes from Gemini's free tier. If Gemini fails, the post fails and you are told;
no paid AI is ever used here.

**Nothing goes out twice.** Main Instagram, LinkedIn, Facebook and Soulnity Instagram each have their own record for the day.
Before posting, Mira saves "sending" to GitHub, so a run that dies half way is noticed by the next one.

- Instagram: Mira looks at the account before every try. If you already posted something that day, it skips Instagram
  (LinkedIn and Facebook still go out).
- LinkedIn and Facebook: if there is no clear answer, Mira doesn't try again and opens an issue asking you to look.
- At most 2 failed tries a day for each place, 45 minutes or more apart. Then a GitHub issue names the place and the
  reason. The second try uses the same words, so it needs no new Gemini call.

### Setup

On GitHub, open **Settings > Secrets and variables > Actions**. Under **Secrets**:

| Secret | For | What |
|---|---|---|
| `GEMINI_API_KEY` | both | the same free key as in `.env` |
| `IG_ACCESS_TOKEN` | both | long-lived token with `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`, `pages_manage_posts` |
| `IG_USER_ID` | both | your main Instagram account's ID (Soulnity uses it only to avoid repeating books) |
| `IG_USER_ID_2` | soulnity | the Soulnity Instagram account's ID |
| `FB_PAGE_ID` | soulnity | the Facebook Page linked to Soulnity |
| `SOULNITY_HANDLE` | soulnity | the handle on the slides, `@_soulnity` |
| `MIRA_CROSSPOST` | LinkedIn, Facebook | `linkedin,facebook` turns both on; `linkedin` is LinkedIn only |
| `LINKEDIN_ACCESS_TOKEN` | LinkedIn | lasts 60 days, see below |
| `FB_PAGE_ID_MAIN`, `MAIN_HANDLE` | main, optional | Mira finds them by itself otherwise |
| `PIXABAY_API_KEY` | both, optional | free line drawings on the slides (real photos need no key) |

Under **Variables** (not Secrets):

| Variable | What |
|---|---|
| `LINKEDIN_TOKEN_EXPIRES` | the date your LinkedIn token ends, like `2027-02-20` |
| `IG_TOKEN_EXPIRES` | optional; Mira asks Instagram itself and only uses this if that fails |

Facebook gets the tech lesson only, with the Instagram words, on the Page linked to your main Instagram. It uses
`IG_ACCESS_TOKEN`, which needs `pages_manage_posts`; a personal profile can't be posted to. Soulnity stays on Instagram.
In `.env`, `MIRA_CROSSPOST=facebook,linkedin` does the same for posts you make on your laptop.

### LinkedIn token, every 60 days

1. The first time only: make a free app at https://www.linkedin.com/developers/ (it asks for a company page) and add the
   products "Share on LinkedIn" and "Sign In with LinkedIn using OpenID Connect".
2. Open https://www.linkedin.com/developers/tools/oauth/token-generator, pick the app, tick `openid`, `profile` and
   `w_member_social`, and make a token.
3. Replace the secret `LINKEDIN_ACCESS_TOKEN`, and set the variable `LINKEDIN_TOKEN_EXPIRES` to 60 days from today.

Mira opens a GitHub issue 7 days before the date, for LinkedIn and for Instagram. LinkedIn gives tokens that renew
themselves only to approved partners, so this step stays yours.

### The 8 AM alarm (cron-job.org)

GitHub's own timer can be hours late, so a free outside timer starts the run and GitHub's timer is the backup. The timer
only starts it; Mira still decides what is due, so extra starts never post twice.

1. GitHub > your picture > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** > Generate.
   Repository access: **Only select repositories**, `Flute22/Mira`. Permissions: **Actions: Read and write** and nothing
   else (GitHub adds "Metadata: Read-only" itself). Expiry: up to 1 year; put the date in your calendar.
2. Make a free account at https://cron-job.org > Create cronjob:
   - URL `https://api.github.com/repos/Flute22/Mira/actions/workflows/daily-post.yml/dispatches`
   - Schedule: every day at **7:50**, **8:05** and **9:00**, time zone **Asia/Kolkata**
   - Advanced: method **POST**, body `{"ref":"main"}`
   - Headers: `Authorization: Bearer <the token>`, `Accept: application/vnd.github+json`, `Content-Type: application/json`
3. Press **Test run**. A good answer is HTTP 204. The token lives only in cron-job.org.

7:50 makes the post and waits until 8:00 to send it. 8:05 is there if that start was lost, 9:00 for a second try. Don't send
`force`.

### Try it without posting

```powershell
python -m mira cloud-daily main dry-run
```

```powershell
python -m mira cloud-daily soulnity dry-run
```

This makes tomorrow's slides, the LinkedIn PDF and the captions in `output\dry-run\` and posts nothing. Add
`--day 2026-12-27` for another day. To post for real by hand: **Actions > daily post > Run workflow** on `main`, and tick
**force** if it isn't 8 AM yet.

**One extra post today:** once today's own post is up, **Actions > daily post > Run workflow** on `main` and tick
**extra**. Each account makes one more, new post (a new lesson or a new book, never one used before) and sends it to
the same places as the 8 AM post. It has its own record, so tomorrow's 8 AM post is the same as always, and it goes
out at most once a day per account: running it again that day does nothing. The timers never tick **extra**.

**Learning stays on your laptop.** The cloud never reads your insights and never saves numbers to GitHub.
While Mira is open on your laptop, the learning agent (`mira/learner.py`) reads your insights once a day and
writes `data/LEARNED.md`: which format, subjects, headlines and hour did best. `data/` is in `.gitignore`, so none of
it goes to GitHub. To change the posting hour, set `cloud.post_hour` in `mira.settings.json` (8 to 22) and push; move
the cron-job.org times too.

**Safety:** keys live only in GitHub Secrets. The workflow runs only on a schedule or when it is started, only
from `main`; its actions are pinned to exact versions; it gets write access only to save `cloud/` and open
issues; GitHub's token isn't left in the checkout; the slide maker runs without any keys; the Soulnity job never
gets the LinkedIn token to post with; every message, log line and saved file is cleaned of anything that looks like a
key or token, and the save step refuses to commit a file that still holds one (or any learning file). In
**Settings > Actions > General**, choose "Require approval for all external contributors" so nobody else's pull request
runs workflows without your OK (pull requests from forks never get your secrets either way).

What Instagram's API can't do: add music, stickers, polls or links to a story; show a story's numbers after
it's gone (24 hours); schedule a post (Mira posts at the time instead).

## Posting to Instagram

Mira posts to your **Instagram Creator or Business account** through the official
Instagram Graph API. You need this once:

1. Link your Instagram account to a **Facebook Page** (Instagram app > Settings > Accounts Center).
2. On the Meta for Developers site, create a free app and add **Facebook Login for Business**
   with the Instagram content publishing permission.
3. Get your Instagram user ID and a long-lived access token, and put them in `.env`
   as `IG_USER_ID` and `IG_ACCESS_TOKEN`. For the cloud, add them as GitHub Secrets. Never commit them.

Until then, use `python -m mira manual <approval>` after G5 and upload the folder by hand.

Instagram's API has no scheduling, so a scheduled post goes out when you run
`python -m mira publish-due` at or after that time (the video file is on your laptop).

## Turning on YouTube later

1. Add `"youtube"` to `platforms` in `mira.settings.json`.
2. Create an OAuth client in Google Cloud with the YouTube Data API v3 turned on, and put
   `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` and `YOUTUBE_REFRESH_TOKEN` in `.env`.

New videos go up as **private** unless you change `youtube_privacy`. A video posted
by an unverified Google Cloud app may stay private until Google reviews the app.

## What the blueprint asks for, and where it is

| Blueprint | Where in Mira |
|---|---|
| 02 Architecture, 18 Orchestrator | `mira/orchestrator.py`: workflow state machine, outbox and inbox, idempotent tasks, retries, dead letters, pause, resume, cancel, revoke, parent and child workflows |
| 03 Agent 1 | `agents/agent1_trend_research.py` and `apify.py`: seven sources plus Apify, URL cleanup, duplicate clusters, trend score, partial-failure handling |
| 04 Agent 2 | `agents/agent2_topic_intelligence.py`: 10 weighted criteria, merging, diversity, feedback from your G1 choices |
| 05 Agent 3 | `agents/agent3_research_factcheck.py`: depth levels 1 to 3, five credibility models, exact-quote evidence, six evidence rules, 10-section fact sheet, source rechecks |
| 15 Agent 4 | `agents/agent4_scriptwriting.py`: short and documentary formats, English and Hindi, claim links, script QA (numbers, quotes, certainty, clickbait, length) |
| 16 Agent 5 | `agents/agent5_video_production.py`: recording brief, asset rights, pause cutting, loudness, captions, render, video QA, thumbnails |
| 17 Agent 6 | `agents/agent6_seo_publishing.py`: platform rules file, metadata, package checks, publish operations with no double posting, manual upload, analytics, lessons |
| 19 Integration registry | `mira/capabilities/platforms.json`, `mira/http.py`, `mira/budget.py` |
| 20 Payload schemas | `mira/schemas/inter-agent-payloads-1.0.schema.json`, `mira/contracts.py` |
| 22 Data model | `mira/db.py`: the blueprint tables in SQLite, append-only audit log, migrations |
| 23 State machines | `mira/states.py` |
| 25 Risk | `mira/retry.py` (failure classes and backoff), `mira/safety.py` (prompt-injection fencing, sensitive topics) |

## What has been tested

- 67 automatic tests run on every push, with a fake Gemini, fake Instagram and
  real FFmpeg: the whole path from topics to posted reel to lesson, every gate's
  rules, revisions at each step, sources going down, quota running out, a broken
  message, an unclear upload, a refused token, scheduling, backups and the
  evidence and script rules.
- Faceless videos: 19 tests, with a fake voice, fake Pixabay answers and real FFmpeg renders, through review,
  notes and posting.
- **Not tested yet:** real Gemini answers, live news feeds, live Apify runs, and real posting to
  Instagram and YouTube. These need your keys and accounts. For faceless videos: the real Edge and Windows voices,
  real Pixabay and Pexels searches, and the Remotion render itself (its design compiles, but it was never drawn
  in the cloud test machine, which has no browser).

## Known limits

- SQLite on your laptop, not PostgreSQL. Good for one creator; the blueprint's
  PostgreSQL setup is future work.
- No n8n: the orchestrator does that job in Python, for free.
- X, Facebook and LinkedIn are off.
- Reddit sometimes blocks automated readers of its feed, mostly from cloud servers like GitHub's. Apify is the backup for that.
- The Agent 3 SQLite package mentioned in the blueprint was not provided, so it
  was rebuilt from the documents.

## Project layout

```
mira/
  orchestrator.py        Central Orchestrator (gates G1-G6, handoffs, recovery)
  db.py                  SQLite tables, audit log, migrations, backups
  contracts.py           Message envelope and payload schema checks
  states.py              State machines
  budget.py              Daily limits and the ₹0 ceiling
  apify.py               Apify client for Reddit and YouTube research (capped)
  retry.py               Failure classes and backoff
  safety.py              Untrusted-text fencing, sensitive-topic flags
  llm.py                 Gemini, prompt registry, model call log
  http.py                Safe web requests
  config.py              Settings and secrets from the environment
  cli.py                 Commands
  agents/                The six agents
  capabilities/          Platform rules
  schemas/               Blueprint payload schemas
tests/                   Automatic tests
mira.settings.json       Your choices (no secrets)
.env.example             List of secrets to fill in .env
```
