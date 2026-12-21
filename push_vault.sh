#!/bin/bash
# Commit and push the converted guides to their git repo (smileyninja/steam-guides-vault).
# Does nothing if the folder isn't a git checkout or nothing changed. Run after obsidian_convert.py.
set -euo pipefail
VAULT="${VAULT_DIR:-$HOME/Sync/Steam Guides}"
[ -d "$VAULT/.git" ] || exit 0
cd "$VAULT"
git add -A
git diff --cached --quiet && exit 0
git commit -q -m "Guides update $(date '+%Y-%m-%d %H:%M')"
git push -q
