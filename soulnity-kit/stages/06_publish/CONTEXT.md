# 06_publish - post and log

One job: post what is due to the Soulnity account and write it down.

## Inputs
- Working (this run): the finished files and `day.json` in the day folder
- Reference (every run): `../../_shared/settings.json`

## Process
1. `python soulnity-kit/_tools/day.py send --yes` posts what is due after you looked at it. With `auto_post` set to `true` in settings.json, `send` works without `--yes`. Only Khushal turns that on.
2. Hours are in `post_times`: book reel 08:00, book carousel or review 13:00, topic reel 19:00.
3. Pictures go out with Mira's `carousel.publish`, reels with Mira's `upload_instagram`. Both get only the Soulnity account.
4. "sending" is saved before anything goes out. A reel without a clear answer is marked `unclear` and never sent again by itself.

## Outputs
- the posts, `day.json`, and new lines in `log/posted.md`

## Check
`day.json` says `posted` with a link. `unclear` or `failed` means: look on Instagram.
