#!/bin/bash
# One-time setup on a machine that reads the Steam guides in Obsidian.
# Clones smileyninja/steam-guides-vault into "<vault>/Steam Guides" and pulls it hourly
# with a systemd user timer. Pulls are fast-forward only: local edits are never overwritten
# (a pull that would clobber them fails instead; see `journalctl --user -u steam-guides-pull`).
#
# Usage: setup_vault_client.sh "/path/to/Obsidian Vault"
set -euo pipefail
VAULT="${1:?usage: $0 /path/to/obsidian-vault}"
REPO="smileyninja/steam-guides-vault"
DEST="$VAULT/Steam Guides"
KEY="$HOME/.ssh/steam_guides_vault"

[ -d "$VAULT" ] || { echo "No such vault folder: $VAULT"; exit 1; }
if [ -e "$DEST" ] && [ ! -d "$DEST/.git" ]; then
    echo "$DEST exists but isn't the guides repo (old Syncthing copy?). Move it aside and rerun."
    exit 1
fi

if [ ! -d "$DEST/.git" ]; then
    if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
        gh auth setup-git
        git clone -q "https://github.com/$REPO.git" "$DEST"
    elif [ -f "$KEY" ]; then
        GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes" git clone -q "git@github.com:$REPO.git" "$DEST"
        git -C "$DEST" config core.sshCommand "ssh -i $KEY -o IdentitiesOnly=yes"
    elif ssh -o BatchMode=yes -T git@github.com 2>&1 | grep -q "successfully authenticated"; then
        git clone -q "git@github.com:$REPO.git" "$DEST"
    else
        mkdir -p "$HOME/.ssh"
        ssh-keygen -q -t ed25519 -N "" -C "steam-guides-vault-$(hostname)" -f "$KEY"
        echo "No GitHub access on this machine. Add this read-only deploy key to $REPO"
        echo "(GitHub > repo Settings > Deploy keys, leave 'Allow write access' off), then rerun:"
        echo
        cat "$KEY.pub"
        exit 2
    fi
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
