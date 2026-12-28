# setup - do this once

One job: switch the Soulnity workspace on inside Mira, for the Soulnity account only.

## Inputs
- `questionnaire.md`: what to ask Khushal first
- `soulnity-daily.yml`: the GitHub run

## Part A, on the laptop (nothing is posted)
1. Ask Khushal everything in the questionnaire in ONE message and write the answers into `_shared/settings.json`.
2. In Mira's `.venv`, from the Mira folder: `pip install -r soulnity-kit/setup/requirements.txt` and `python soulnity-kit/_tools/voice.py --setup` (free, about 350 MB).
3. Run `python -m pytest soulnity-kit/tests -q` and `python -m pytest -q`. Both must pass.
4. Plan his book: `python soulnity-kit/_tools/day.py book "Title by Author" --start <today>`, then `python soulnity-kit/_tools/day.py make --all`. This is the review day. Then set `start:` in book.md one day back, run `make --all` again for a full day, and set the real date afterwards.
5. Show him the review post, both reels and the carousel. Fix what he does not like in the guides. STOP here until he says yes.

## Part B, after his yes (this changes live posting, so ask again before step 7)
6. Set `auto_post` to `true`.
7. Turn off the old Soulnity post: in `.github/workflows/daily-post.yml` delete only the two matrix lines `- auto: soulnity` and `state: cloud/soulnity.json`. Without this, two systems post to the same account. The main account's post stays as it is.
8. Copy `soulnity-kit/setup/soulnity-daily.yml` to `.github/workflows/soulnity-daily.yml`.
9. Add a card for this kit in `map/objects/publishing/` and correct the cards `cloud-daily.md` and `carousel.md`, as Mira's AGENTS.md asks.
10. Push only when he says so.

## Rules
- Keys stay in `.env` and GitHub Secrets. The repo is public: no keys, tokens or insight numbers in any file here.
- Do not change code in `mira/`. Everything new lives in `soulnity-kit/`.

## Outputs
- answers in `_shared/settings.json`

## Check
Khushal watched the test reels and looked at the review and the carousel, and said yes.
