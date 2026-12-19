#!/usr/bin/env python3
"""
fetch_specs.py: fill the game_specs table for every game in steam_picker.db.

  --seed FILE.csv   Load genres/categories/tags/platforms from a FronkonGames
                    games.csv (or a subset of it with the same columns). Instant.
                    https://huggingface.co/datasets/FronkonGames/steam-games-dataset
  --steam           Steam store appdetails: requirements (+ genres etc. for games
                    the seed missed). ~1.5 s per game, Steam rate-limits.
  --deck            Valve's Steam Deck compatibility rating + "small text" flag.
  --protondb        ProtonDB community tier (unofficial endpoint).
  --all             --steam --deck --protondb, run side by side.
  --refresh         Re-fetch rows that already have data (default: only missing).
  --reparse         Recompute the parsed numbers from stored text (no network).
                    Run after changing the parsing rules in specs.py.

The three network sources use different servers and run in parallel threads,
so a full run of ~1,200 games takes about 30 minutes in the background.
"""
import argparse
import csv
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

import specs

DB_FILE = Path.home() / "steam-guides" / "steam_picker.db"
UA = {"User-Agent": "steam-guides-picker/1.0 (personal library tool)"}
LOG_LOCK = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    with LOG_LOCK:
        print(time.strftime("%H:%M:%S"), msg, flush=True)


def ensure_rows(conn):
    conn.execute("INSERT OR IGNORE INTO game_specs (appid) SELECT appid FROM games")
    conn.commit()


def split_list(s):
    return [x.strip() for x in (s or "").split(",") if x.strip()]


# ── Seed from FronkonGames CSV ───────────────────────────────────────────────

def seed(conn, path):
    csv.field_size_limit(10**9)
    owned = {r[0] for r in conn.execute("SELECT appid FROM games")}
    n = 0
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                appid = int(row["AppID"])
            except (KeyError, ValueError):
                continue
            if appid not in owned:
                continue
            conn.execute("""UPDATE game_specs SET release_date=?, win=?, mac=?, linux=?,
                categories=?, genres=?, tags=?, metacritic=?, seed_source='fronkon'
                WHERE appid=?""", (
                row.get("Release date", ""),
                int(row.get("Windows") == "True"), int(row.get("Mac") == "True"),
                int(row.get("Linux") == "True"),
                json.dumps(split_list(row.get("Categories"))),
                json.dumps(split_list(row.get("Genres"))),
                json.dumps(split_list(row.get("Tags"))),
                int(row.get("Metacritic score") or 0) or None,
                appid))
            n += 1
    conn.commit()
    log(f"seed: {n} of {len(owned)} owned games found in {Path(path).name}")


# ── Steam store appdetails ───────────────────────────────────────────────────

def _reqs(data, key):
    r = data.get(key)
    return r if isinstance(r, dict) else {}


def steam_worker(refresh):
    conn = specs.connect(DB_FILE)
    where = "" if refresh else "WHERE steam_fetched IS NULL"
    ids = [r[0] for r in conn.execute(f"SELECT appid FROM game_specs {where} ORDER BY appid")]
    log(f"steam: {len(ids)} games to fetch")
    delay = 1.6
    for i, appid in enumerate(ids, 1):
        try:
            resp = requests.get("https://store.steampowered.com/api/appdetails",
                                params={"appids": appid, "cc": "us", "l": "english"},
                                headers=UA, timeout=30)
            if resp.status_code == 429:
                log("steam: rate limited, pausing 5 min")
                time.sleep(300)
                resp = requests.get("https://store.steampowered.com/api/appdetails",
                                    params={"appids": appid, "cc": "us", "l": "english"},
                                    headers=UA, timeout=30)
            body = (resp.json() or {}).get(str(appid), {})
        except Exception as e:  # network or JSON error: record it, keep going
            conn.execute("UPDATE game_specs SET steam_fetched=?, steam_status=? WHERE appid=?",
                         (now(), f"error: {e}"[:200], appid))
            conn.commit()
            time.sleep(delay)
            continue

        if not body.get("success"):
            conn.execute("UPDATE game_specs SET steam_fetched=?, steam_status='delisted', "
                         "req_source=COALESCE(req_source,'none') WHERE appid=?", (now(), appid))
        else:
            d = body["data"]
            pc, lx = _reqs(d, "pc_requirements"), _reqs(d, "linux_requirements")
            src = "steam-pc" if pc.get("minimum") else ("steam-linux" if lx.get("minimum") else "none")
            reqs = pc if src == "steam-pc" else lx
            min_t = specs.html_to_text(reqs.get("minimum", ""))
            rec_t = specs.html_to_text(reqs.get("recommended", ""))
            p = specs.parse_requirements(min_t, rec_t)
            plat = d.get("platforms") or {}
            conn.execute("""UPDATE game_specs SET min_text=?, rec_text=?, req_source=?,
                min_ram_gb=?, rec_ram_gb=?, disk_gb=?, min_dx=?, min_gpu_tier=?, rec_gpu_tier=?,
                min_quad=?, steam_fetched=?, steam_status='ok',
                win=COALESCE(win,?), mac=COALESCE(mac,?), linux=COALESCE(linux,?),
                release_date=COALESCE(release_date,?),
                genres=CASE WHEN genres IS NULL OR genres='[]' THEN ? ELSE genres END,
                categories=CASE WHEN categories IS NULL OR categories='[]' THEN ? ELSE categories END,
                seed_source=COALESCE(seed_source,'steam')
                WHERE appid=?""", (
                min_t, rec_t, src, p["min_ram_gb"], p["rec_ram_gb"], p["disk_gb"], p["min_dx"],
                p["min_gpu_tier"], p["rec_gpu_tier"], p["min_quad"], now(),
                int(bool(plat.get("windows"))), int(bool(plat.get("mac"))),
                int(bool(plat.get("linux"))),
                (d.get("release_date") or {}).get("date", ""),
                json.dumps([g["description"] for g in d.get("genres", [])]),
                json.dumps([c["description"] for c in d.get("categories", [])]),
                appid))
        conn.commit()
        if i % 50 == 0:
            log(f"steam: {i}/{len(ids)}")
        time.sleep(delay)
    log("steam: done")
    conn.close()


# ── Steam Deck compatibility ─────────────────────────────────────────────────

def deck_worker(refresh):
    conn = specs.connect(DB_FILE)
    where = "" if refresh else "WHERE deck_fetched IS NULL"
    ids = [r[0] for r in conn.execute(f"SELECT appid FROM game_specs {where} ORDER BY appid")]
    log(f"deck: {len(ids)} games to fetch")
    for i, appid in enumerate(ids, 1):
        try:
            r = requests.get("https://store.steampowered.com/saleaction/ajaxgetdeckappcompatibilityreport",
                             params={"nAppID": appid, "l": "english"}, headers=UA, timeout=30)
            res = (r.json() or {}).get("results") or {}
            cat = int(res.get("resolved_category") or 0)
            tokens = " ".join(it.get("loc_token", "") for it in res.get("resolved_items") or [])
            small = int("TextIsNotLegible" in tokens)
            conn.execute("UPDATE game_specs SET deck_status=?, deck_small_text=?, deck_fetched=? "
                         "WHERE appid=?", (cat, small, now(), appid))
            conn.commit()
        except Exception as e:
            log(f"deck: {appid} {e}")
        if i % 100 == 0:
            log(f"deck: {i}/{len(ids)}")
        time.sleep(1.2)
    log("deck: done")
    conn.close()


# ── ProtonDB ─────────────────────────────────────────────────────────────────

def protondb_worker(refresh):
    conn = specs.connect(DB_FILE)
    where = "" if refresh else "WHERE proton_fetched IS NULL"
    ids = [r[0] for r in conn.execute(f"SELECT appid FROM game_specs {where} ORDER BY appid")]
    log(f"protondb: {len(ids)} games to fetch")
    for i, appid in enumerate(ids, 1):
        try:
            r = requests.get(f"https://www.protondb.com/api/v1/reports/summaries/{appid}.json",
                             headers=UA, timeout=30)
            if r.status_code == 404:
                vals = ("", "", 0)
            else:
                j = r.json()
                vals = (j.get("tier", ""), j.get("confidence", ""), int(j.get("total") or 0))
            conn.execute("UPDATE game_specs SET proton_tier=?, proton_conf=?, proton_total=?, "
                         "proton_fetched=? WHERE appid=?", (*vals, now(), appid))
            conn.commit()
        except Exception as e:
            log(f"protondb: {appid} {e}")
        if i % 100 == 0:
            log(f"protondb: {i}/{len(ids)}")
        time.sleep(0.8)
    log("protondb: done")
    conn.close()


def reparse(conn):
    n = 0
    for r in conn.execute("SELECT appid, min_text, rec_text FROM game_specs WHERE min_text IS NOT NULL").fetchall():
        p = specs.parse_requirements(r["min_text"] or "", r["rec_text"] or "")
        conn.execute("""UPDATE game_specs SET min_ram_gb=?, rec_ram_gb=?, disk_gb=?, min_dx=?,
            min_gpu_tier=?, rec_gpu_tier=?, min_quad=? WHERE appid=?""",
            (p["min_ram_gb"], p["rec_ram_gb"], p["disk_gb"], p["min_dx"],
             p["min_gpu_tier"], p["rec_gpu_tier"], p["min_quad"], r["appid"]))
        n += 1
    conn.commit()
    log(f"reparse: {n} games")


def main():
    global DB_FILE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", metavar="CSV")
    ap.add_argument("--steam", action="store_true")
    ap.add_argument("--deck", action="store_true")
    ap.add_argument("--protondb", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--reparse", action="store_true")
    ap.add_argument("--db", default=str(DB_FILE))
    a = ap.parse_args()

    DB_FILE = Path(a.db)
    conn = specs.connect(DB_FILE)
    ensure_rows(conn)
    if a.seed:
        seed(conn, a.seed)
    if a.reparse:
        reparse(conn)
    conn.close()

    jobs = []
    if a.steam or a.all:
        jobs.append(steam_worker)
    if a.deck or a.all:
        jobs.append(deck_worker)
    if a.protondb or a.all:
        jobs.append(protondb_worker)
    if not jobs and not (a.seed or a.reparse):
        ap.print_help()
        sys.exit(1)
    threads = [threading.Thread(target=j, args=(a.refresh,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
