#!/usr/bin/env bash
# Saves what the Soulnity day remembers (words, links, the log). Never a file that holds a key, never pictures or videos.
set -euo pipefail
git add soulnity-kit/days soulnity-kit/log soulnity-kit/books
if git diff --cached --quiet; then exit 0; fi
git diff --cached --name-only -z --diff-filter=d | xargs -0 python -m mira.safety
gh auth setup-git
git config user.name "mira-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -q -m "Soulnity $(date -u +%F)"
for i in 1 2 3 4 5; do
  if git pull -q --rebase --autostash && git push -q; then exit 0; fi
  sleep $((i * 3))
done
echo "::error::Couldn't save the Soulnity day."
exit 1
