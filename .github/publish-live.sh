#!/usr/bin/env bash
# Publish live/quotes.json to the "live" branch, replacing it each time (no history growth).
set -e
[ -f live/quotes.json ] || { echo "no live quotes"; exit 0; }
cd live
rm -rf .git
git init -q -b live
git config user.name "stock-scanner-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A
git commit -q -m "Live prices $(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')"
git push -q --force "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" HEAD:live
rm -rf .git
echo "published live prices"
