#!/usr/bin/env bash
# Saves what one daily post remembers (one small JSON file) to main. Never saves a file that holds a key.
# Stops with an error when it can't be saved, so nothing is posted without its record.
set -euo pipefail
for path in "$@"; do                   # the record itself, and for the main account the kit's new drawings
  if [ -e "$path" ]; then git add -- "$path"; fi
done
if git diff --cached --quiet; then exit 0; fi
# never save a key or token to the public repo: stop if the file holds one
python -m mira.safety $(git diff --cached --name-only)
# and never numbers from insights: those stay on the laptop
if git diff --cached --name-only | grep -v '^mira-carousel/illustrations/' | grep -qiE 'learned|learner'; then
  echo "::error::Learning files belong on the laptop only."; exit 1
fi
gh auth setup-git
git config user.name "mira-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git commit -q -m "Mira cloud $(date -u +%F)"
for i in 1 2 3 4 5; do                 # the other daily post may be saving its own file at the same moment
  if git pull -q --rebase --autostash && git push -q; then exit 0; fi
  sleep $((i * 3))
done
echo "::error::Couldn't save $*."
exit 1
