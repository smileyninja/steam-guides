#!/bin/bash
# One-time setup on a machine that reads the Steam guides in Obsidian.
# Puts smileyninja/steam-guides-vault at "<vault>/Steam Guides" and pulls it hourly with a
# systemd user timer. Pulls are fast-forward only: local edits are never overwritten (a pull
# that would clobber them fails instead; see `journalctl --user -u steam-guides-pull`).
#
# If "Steam Guides" already exists (an old Syncthing copy, say), it is merged in place:
#   - files missing locally are filled in from the repo
#   - files that differ from the repo: local copy backed up to ~/steam-guides-merge-backup-*,
#     repo version takes its place (so hourly pulls keep working)
#   - local-only files are kept and listed (Syncthing .stfolder/.stversions/conflicts ignored)
#
# Usage: setup_vault_client.sh "/path/to/Obsidian Vault"
set -euo pipefail
VAULT="${1:?usage: $0 /path/to/obsidian-vault}"
REPO="smileyninja/steam-guides-vault"
DEST="$VAULT/Steam Guides"
KEY="$HOME/.ssh/steam_guides_vault"

[ -d "$VAULT" ] || { echo "No such vault folder: $VAULT"; exit 1; }

if [ ! -d "$DEST/.git" ]; then
    # Pick how to reach the private repo
    SSHCMD=""
    if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
        gh auth setup-git
        URL="https://github.com/$REPO.git"
    elif [ -f "$KEY" ]; then
        URL="git@github.com:$REPO.git"
        SSHCMD="ssh -i $KEY -o IdentitiesOnly=yes"
    elif ssh -o BatchMode=yes -T git@github.com 2>&1 | grep -q "successfully authenticated"; then
        URL="git@github.com:$REPO.git"
    else
        mkdir -p "$HOME/.ssh"
        ssh-keygen -q -t ed25519 -N "" -C "steam-guides-vault-$(hostname)" -f "$KEY"
        echo "No GitHub access on this machine. Add this read-only deploy key to $REPO"
        echo "(GitHub > repo Settings > Deploy keys, leave 'Allow write access' off), then rerun:"
        echo
        cat "$KEY.pub"
        exit 2
    fi

    # Clone without checking out; nothing in the vault is touched if this fails
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    GIT_SSH_COMMAND="${SSHCMD:-ssh}" git clone -q --no-checkout "$URL" "$TMP/repo"
    [ -n "$SSHCMD" ] && git -C "$TMP/repo" config core.sshCommand "$SSHCMD"
    printf '.stfolder\n.stversions\n*.sync-conflict-*\n' >> "$TMP/repo/.git/info/exclude"

    if [ -e "$DEST" ]; then
        echo "Merging the existing $DEST with the repo..."
    fi
    mkdir -p "$DEST"
    mv "$TMP/repo/.git" "$DEST/.git"
    cd "$DEST"
    git reset -q          # index = repo's files; working files left as they are

    # Repo files that differ locally: back up the local copy before taking the repo's
    mapfile -d '' changed < <(git diff --name-only -z --diff-filter=M)
    if (( ${#changed[@]} )); then
        BK="$HOME/steam-guides-merge-backup-$(date +%Y%m%d-%H%M%S)"
        for f in "${changed[@]}"; do
            mkdir -p "$BK/$(dirname "$f")"
            cp -p -- "$f" "$BK/$f"
        done
        echo "${#changed[@]} local file(s) differed from the repo; local copies saved in $BK"
    fi
    git checkout -q -- .  # fill in missing files, take repo versions of differing ones

    mapfile -t extra < <(git ls-files --others --exclude-standard)
    if (( ${#extra[@]} )); then
        echo "${#extra[@]} local-only file(s) kept (not in the repo; push upstream by hand if wanted):"
        printf '  %s\n' "${extra[@]:0:20}"
        (( ${#extra[@]} > 20 )) && echo "  ... and $(( ${#extra[@]} - 20 )) more (git -C \"$DEST\" status)"
    fi
    cd - >/dev/null
fi

GIT="$(command -v git)"
UNIT_DIR="$HOME/.config/systemd/user"
mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/steam-guides-pull.service" <<UNIT
[Unit]
Description=Pull Steam guides into the Obsidian vault
After=network-online.target

[Service]
Type=oneshot
ExecStart=$GIT -C "$DEST" pull --ff-only -q
UNIT
cat > "$UNIT_DIR/steam-guides-pull.timer" <<UNIT
[Unit]
Description=Pull Steam guides hourly

[Timer]
OnBootSec=2min
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now steam-guides-pull.timer
systemctl --user start steam-guides-pull.service
echo "Done: $(ls "$DEST" | wc -l) entries in $DEST; pulls hourly."
