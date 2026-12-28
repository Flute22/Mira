# 02_topic - pick today's topic

One job: choose the one philosophy or history topic that helps people most right now.

## Inputs
- Working (this run): `../../log/posted.md`
- Reference (every run): `../../_shared/topics.md`

## Process
1. `day.py make` does this. It sends topics.md and all past titles (this log, `cloud/cloud.json` and `cloud/soulnity.json`) to Gemini and gets 3 topics back, best first.
2. The first topic whose facts hold is used. The others are backups.

To change what gets picked, change `topics.md`. Mira's own research looks for AI news, so it is not used for Soulnity.

## Outputs
- `days/YYYY-MM-DD/topic.md`

## Check
`day.py` moves to the next topic when fewer than 3 facts pass, and says why in topic.md.
