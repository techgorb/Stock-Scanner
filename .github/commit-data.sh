#!/usr/bin/env bash
# Commit the data/ folder back to main.
#   commit-data.sh "message" ["command to redo the change"]
# If another job pushed first, we never overwrite its work: we reset to the newest main,
# redo this job's change on top of it (when a redo command is given), and push again.
set -e
MSG="$1"
REDO="$2"
git config user.name "stock-scanner-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
for i in 1 2 3 4 5 6; do
  git add data/
  if git diff --cached --quiet; then echo "No changes"; exit 0; fi
  git commit -q -m "$MSG $(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')"
  if git push -q origin HEAD:main; then echo "pushed"; exit 0; fi
  echo "main moved on; retrying ($i)"
  git fetch -q origin main
  if [ -n "$REDO" ]; then
    git reset -q --hard origin/main
    eval "$REDO"
  else
    # no redo command: put back only the files THIS job changed, on top of the newest main
    # (your manual trades are safe: they live in data/manual_trades.jsonl, which these jobs never write,
    #  and the next price check re-applies any trade missing from the portfolio)
    OURS=$(git rev-parse HEAD)
    CHANGED=$(git diff --name-only HEAD~1 HEAD -- data/)
    git reset -q --hard origin/main
    [ -n "$CHANGED" ] && git checkout -q "$OURS" -- $CHANGED
  fi
  sleep $((i * 5))
done
exit 1
