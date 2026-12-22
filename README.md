# steam-guides

Scrapes Steam community guides for games in your library, converts them to markdown, and serves them via SilverBullet (self-hosted web app) while also syncing to Obsidian via Syncthing.

## Components

| File | Purpose |
|------|---------|
| `picker/app.py` | Flask web app — browse/select games, trigger downloads |
| `picker/steam_dump.py` | Fetches Steam library, enriches with SteamSpy tags, manages SQLite DB |
| `picker/fetch_specs.py` | Fills system requirements, Steam Deck rating, ProtonDB tier and categories per game |
| `picker/specs.py` | Requirements parsing, machine profiles and the "will it run" rules |
| `scrape_overnight.sh` | Overnight batch scraper (runs selected games not yet downloaded) |
| `obsidian_convert.py` | Converts raw `.md` guides → Obsidian format with frontmatter and dataview index; also copies to SilverBullet space |
| `silverbullet.service` | systemd user service template for SilverBullet |

## Setup

**Requirements:** Python 3.10+, Flask, a Steam Web API key ([get one here](https://steamcommunity.com/dev/apikey))

```bash
# Install scraper dependencies
cd steam-guide-scraper
python3 -m venv venv
venv/bin/pip install -r requirements.txt

# Populate the database with your Steam library
cd picker
python3 steam_dump.py --api-key YOUR_STEAM_API_KEY

# Start the web picker
python3 app.py   # http://localhost:5001 (set PICKER_HOST to bind elsewhere)
```

## Web Picker

Browse your Steam library at `http://localhost:5001`. Filter by tag, genre, or search by name. Select games and use the overnight scrape to batch-download guides, or hit **↓ Get** on any row to download immediately.

The Steam API key can also be saved in the UI via the ⚙ settings panel.

## Specs: what runs where

`/specs` lists every game with minimum/recommended requirements, genres and tags,
ProtonDB tier, native-Linux flag, Valve's Steam Deck rating, and a fit rating per
machine (`great` = meets recommended, `runs` = meets minimum, `maybe`, `no`, `?`).
Columns sort on click; filter by name, category, machine, native Linux, or hide
games Valve flags as having text too small at 1280×800. Click a row for the full
requirement text and the reasons behind each rating. Export the visible rows, or
everything, as CSV or Markdown (`/specs/export.csv`, `/specs/export.md`).

**Your own specs:** open a game's row and click **✎ Edit specs** to enter RAM, disk,
DirectX, GPU tiers, a per-machine rating, or notes. Blank fields keep the fetched value.
Edits live in their own `game_overrides` table, so refreshes never overwrite them; edited
games show ✎, and **Clear my edits** reverts. Useful for games delisted from the store.

Machines are defined in `MACHINES` in `picker/specs.py`; edit them for your own hardware.
The fit rating is a rule of thumb from free-text requirements; GPU names are mapped to
rough performance tiers (0–6, documented in `specs.py`).

```bash
cd picker
# 1. Instant: genres/categories/tags/platforms from the FronkonGames dataset (CC-BY-4.0)
#    https://huggingface.co/datasets/FronkonGames/steam-games-dataset  (games.csv, ~530 MB)
python3 fetch_specs.py --seed /path/to/games.csv
# 2. Background (~30 min for 1,200 games): Steam requirements, Deck rating, ProtonDB
python3 fetch_specs.py --all
# Later: only new games are fetched; --refresh re-fetches all; --reparse re-applies
# parsing rules to stored text without network calls.
```

## Obsidian on other machines (git)

The converted guides (`~/Sync/Steam Guides`) are a git checkout of the private repo
`smileyninja/steam-guides-vault`. After each download the picker runs `push_vault.sh`,
which commits and pushes any changes; it does nothing if the folder isn't a git checkout.
The host pushes with its own write deploy key (`core.sshCommand` in that checkout).

On each machine that reads the guides, run once:

```bash
curl -fsSLO https://raw.githubusercontent.com/smileyninja/steam-guides/main/setup_vault_client.sh
bash setup_vault_client.sh "$HOME/path/to/Obsidian Vault"
```

It clones into `<vault>/Steam Guides` (merging into an existing folder there: missing files filled
in, differing ones backed up to `~/steam-guides-merge-backup-*` and replaced, local-only files kept) and installs an hourly `steam-guides-pull` systemd user
timer (fast-forward only, so local edits are never overwritten). It uses `gh` if logged in,
else an SSH key GitHub knows; failing both, it makes a read-only deploy key and prints it.

## Overnight Pipeline

Add to crontab (`crontab -e`) to run nightly at 2 AM:

```
0 2 * * * /bin/bash ~/steam-guides/scrape_overnight.sh && python3 ~/steam-guides/obsidian_convert.py && /bin/bash ~/steam-guides/push_vault.sh >> ~/steam-guides/overnight_scrape.log 2>&1
```

For weekly Steam library refresh (Sundays at 1 AM):

```
0 1 * * 0 /path/to/venv/bin/python ~/steam-guides/picker/steam_dump.py --api-key $(cat ~/steam-guides/.steam_api_key) >> ~/steam-guides/overnight_scrape.log 2>&1
```

Save your API key to `~/steam-guides/.steam_api_key` so the cron job can read it.

## Output

- Raw guides saved to `~/steam-guides/<Game Name>/`
- Converted guides written to `~/Sync/Steam Guides/` (Syncthing → Obsidian on all devices)
- Copied to `~/silverbullet/space/Steam Guides/` (served by SilverBullet)

## SilverBullet

SilverBullet is a self-hosted web note app that serves the guides over HTTPS on your Tailnet. Access from any device via browser — no Obsidian install needed.

**Install (binary, Linux x86_64):**

```bash
mkdir -p ~/silverbullet/space
curl -L -o /tmp/silverbullet.zip https://github.com/silverbulletmd/silverbullet/releases/latest/download/silverbullet-server-linux-x86_64.zip
unzip /tmp/silverbullet.zip -d ~/silverbullet/
chmod +x ~/silverbullet/silverbullet
```

**systemd user service:**

```bash
cp silverbullet.service ~/.config/systemd/user/silverbullet.service
# Edit SB_USER=username:password in the service file before enabling
systemctl --user daemon-reload
systemctl --user enable --now silverbullet
loginctl enable-linger $USER
```

**HTTPS via Tailscale (run once):**

```bash
sudo tailscale set --operator=$USER
tailscale serve --bg 3000
```

Access at `https://<hostname>.<tailnet>.ts.net` from any Tailscale device.

**Upgrade:**

```bash
~/silverbullet/silverbullet upgrade
systemctl --user restart silverbullet
```
