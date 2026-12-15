#!/usr/bin/env bash
# Commit the data/ folder back to main, retrying if another run pushed first.
set -e
git config user.name "stock-scanner-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add data/
if git diff --cached --quiet; then echo "No changes"; exit 0; fi
git commit -m "$1 $(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')"
for i in 1 2 3 4 5; do
  if git pull --rebase -X theirs origin main && git push origin HEAD:main; then exit 0; fi
  sleep $((i * 10))
done
exit 1
