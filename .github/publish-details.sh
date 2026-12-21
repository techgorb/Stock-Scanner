#!/usr/bin/env bash
# Publish data/details/*.json (charts for the in-app stock page) to the "details" branch,
# replacing it each time so the repository history does not grow every day.
set -e
[ -d data/details ] || { echo "no detail files"; exit 0; }
cd data/details
rm -rf .git
git init -q -b details
git config user.name "stock-scanner-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A
git commit -q -m "Stock detail data $(TZ=America/New_York date '+%Y-%m-%d %H:%M ET')"
git push -q --force "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" HEAD:details
rm -rf .git
echo "published $(ls | wc -l) detail files"
