"""
specs.py: system requirements storage, parsing and per-machine fit ratings.

Data lives in the `game_specs` table of steam_picker.db (one row per appid,
joined to `games`). fetch_specs.py fills it; app.py reads it for /specs.

The fit rating is a rule of thumb. Steam requirements are free text written
by publishers, so parsing is best-effort: every rating carries the reasons
it was given, and the raw text is kept next to the parsed numbers.
"""
import html
import json
import re
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_specs (
    appid          INTEGER PRIMARY KEY,
    release_date   TEXT,
    win            INTEGER,
    mac            INTEGER,
    linux          INTEGER,
    categories     TEXT,     -- JSON list, Steam store categories (Single-player, ...)
    genres         TEXT,     -- JSON list
    tags           TEXT,     -- JSON list, user tags, most-voted first
    metacritic     INTEGER,
    seed_source    TEXT,     -- 'fronkon' | 'steam'
    min_text       TEXT,     -- requirements as plain text, one "Key: value" per line
    rec_text       TEXT,
    req_source     TEXT,     -- 'steam-pc' | 'steam-linux' | 'none'
    min_ram_gb     REAL,
    rec_ram_gb     REAL,
    disk_gb        REAL,
    min_dx         INTEGER,
    min_gpu_tier   INTEGER,
    rec_gpu_tier   INTEGER,
    min_quad       INTEGER,  -- minimum CPU asks for 4+ cores
    steam_fetched  TEXT,
    steam_status   TEXT,     -- 'ok' | 'delisted' | 'error: ...'
    deck_status    INTEGER,  -- 0 unknown, 1 unsupported, 2 playable, 3 verified
    deck_small_text INTEGER, -- Valve flagged interface text as not legible at 1280x800
    deck_fetched   TEXT,
    proton_tier    TEXT,     -- platinum/gold/silver/bronze/borked/pending, '' = no reports
    proton_conf    TEXT,
    proton_total   INTEGER,
    proton_fetched TEXT
);

-- Values entered by hand on the /specs page. NULL = use the fetched value.
-- Never written by fetch_specs.py, so a refresh keeps them.
CREATE TABLE IF NOT EXISTS game_overrides (
    appid        INTEGER PRIMARY KEY,
    min_ram_gb   REAL,
    rec_ram_gb   REAL,
    disk_gb      REAL,
    min_dx       INTEGER,
    min_gpu_tier INTEGER,
    rec_gpu_tier INTEGER,
    fit_x250     TEXT,
    fit_deck     TEXT,
    fit_dmx300   TEXT,
    notes        TEXT,
    updated      TEXT
);
"""


def connect(db_file):
    conn = sqlite3.connect(db_file, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


# ── Requirements text parsing ────────────────────────────────────────────────

def html_to_text(raw):
    """Steam's requirement HTML → 'Key: value' lines."""
    if not raw:
        return ""
    s = re.sub(r"(?i)<br\s*/?>|</li>|<li>", "\n", raw)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\t", " ")
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in s.splitlines()]
    lines = [ln for ln in lines if ln and ln.lower().rstrip(":") not in ("minimum", "recommended")]
    return "\n".join(lines)


def _field(text, *keys):
    """Value of the first line whose label contains one of keys."""
    for ln in text.splitlines():
        if ":" not in ln:
            continue
        label, val = ln.split(":", 1)
        label = label.lower()
        if any(k in label for k in keys):
            return val.strip()
    return ""


def _size_gb(s):
    """'2GB RAM' → 2.0, '512 MB' → 0.5. Takes the first size found."""
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(TB|GB|G\b|MB|M\b)", s, re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", "."))
    unit = m.group(2).upper()
    if unit.startswith("T"):
        return n * 1024
    if unit.startswith("M"):
        return round(n / 1024, 2)
    return n


def _dx(text):
    val = _field(text, "directx")
    m = re.search(r"(\d{1,2})", val)
    if m:
        return int(m.group(1))
    m = re.search(r"directx\s*(?:version\s*)?(\d{1,2})", text, re.I)
    return int(m.group(1)) if m else None


# GPU tiers, rough performance classes:
#   0  any / integrated before Intel HD 4000, <=256 MB cards
#   1  Intel HD 4000-6000, GeForce 8/9 & GT 2xx-4xx, Radeon HD 2000-5000   ← X250 (HD 5500)
#   2  GTX 460-650, GT 7xx, Radeon HD 6000-7700, R7, Intel Iris/UHD 6xx+
#   3  GTX 660-1050 Ti, HD 7800+, R9, RX 460-560                          ← Steam Deck
#   4  GTX 970-1660, RX 470-590, Vega                                     ← DMX300 (1660 SUPER)
#   5  GTX 1070-1080 Ti, RTX 20xx, RX 5000
#   6  RTX 30xx+, RX 6000+, Arc
def _nv_tier(n):
    if n >= 6000:            # GeForce 6600, 7900, 8800, 9600 …
        return 0 if n < 8000 else 1
    if n >= 4000:            # RTX 4060 etc.
        return 6
    if n >= 3000:
        return 6
    if n >= 2000:
        return 5
    if n >= 1600:
        return 4
    if n >= 1000:
        if n < 1050:
            return 2         # GT 1030
        if n < 1060:
            return 3         # GTX 1050 / Ti
        return 4 if n < 1070 else 5
    if n >= 970:
        return 4
    if n >= 900:
        return 3
    if n >= 700:
        return 3 if n >= 750 else 2
    if n >= 600:
        return 3 if n >= 660 else 2
    if n >= 450:
        return 2
    return 1                 # GT 2xx-4xx


def _amd_hd_tier(n):
    if n < 6000:
        return 1
    if n < 7800:
        return 2
    return 3


def _amd_rx_tier(n):
    if n >= 6000:
        return 6
    if n >= 5000:
        return 5
    if n >= 470:
        return 4
    return 3


def gpu_tier(text):
    """Lowest tier that satisfies the listed graphics alternatives, or None."""
    g = _field(text, "graphic", "video", "gpu")
    if g:
        return _gpu_from_string(g, allow_vram=True)
    # Unlabelled one-line requirements ("500 mhz processor, 96mb ram, 16mb video card").
    t = _gpu_from_string(text, allow_vram=False)
    if t is not None:
        return t
    m = re.search(r"(\d+(?:\.\d+)?)\s*(gb|mb)\+?\s*(?:of\s*)?(?:vram|video|graphics)", text, re.I)
    if m:
        return _gpu_from_string(m.group(0), allow_vram=True)
    return None


def _gpu_from_string(s, allow_vram):
    s = s.lower()
    tiers = []
    for m in re.finditer(r"rtx\s*(\d{4})", s):
        tiers.append(_nv_tier(int(m.group(1))))
    for m in re.finditer(r"(?:gtx|gts|gt|geforce)\s*(\d{3,4})", s):
        tiers.append(_nv_tier(int(m.group(1))))
    for m in re.finditer(r"(?:nvidia|nv)\s*(\d{4})\b", s):
        tiers.append(_nv_tier(int(m.group(1))))
    for m in re.finditer(r"\brx\s*(?:vega|(\d{3,4}))", s):
        tiers.append(4 if m.group(1) is None else _amd_rx_tier(int(m.group(1))))
    for m in re.finditer(r"\br9\s*\d", s):
        tiers.append(3)
    for m in re.finditer(r"\br7\s*\d", s):
        tiers.append(2)
    for m in re.finditer(r"(?:radeon|ati|amd)?\s*hd\s*(\d{4})", s):
        n = int(m.group(1))
        if "intel" not in s[max(0, m.start() - 12):m.start()]:
            tiers.append(_amd_hd_tier(n))
    if re.search(r"intel\s*(?:uhd|iris)", s):
        tiers.append(2)
    elif re.search(r"intel\s*(?:hd|graphics)", s):
        tiers.append(1)
    if "arc a" in s:
        tiers.append(6)
    if tiers:
        return min(tiers)
    if not allow_vram:
        return None
    # No model named: fall back on VRAM, then keywords.
    vram = _size_gb(s)
    if vram is not None:
        if vram <= 0.25:
            return 0
        if vram <= 0.5:
            return 1
        if vram <= 1:
            return 2
        if vram <= 2:
            return 3
        if vram <= 4:
            return 4
        return 5
    # Only an API version named ("3D card compatible with DirectX 7").
    m = re.search(r"(?:directx|dx)\s*(?:version\s*)?(\d{1,2})", s)
    if m:
        v = int(m.group(1))
        return 0 if v <= 8 else (1 if v <= 11 else 2)
    m = re.search(r"opengl\s*(\d)", s)
    if m:
        v = int(m.group(1))
        return 0 if v <= 1 else (1 if v <= 3 else 2)
    if re.search(r"integrated|onboard|\bany\b|3d (?:graphics|video) (?:card|accelerator)", s):
        return 1
    return None


def needs_quad(text):
    p = _field(text, "processor", "cpu").lower()
    return int(bool(re.search(r"quad|4[- ]core|four[- ]core|6[- ]core|8[- ]core|ryzen|i[579][- ]?[2-9]\d{3}|i[579]-1\d{4}", p)))


def _ram(text):
    v = _size_gb(_field(text, "memory", "ram"))
    if v is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(gb|mb)\s*(?:of\s*)?(?:system\s*)?(?:ram|memory)", text, re.I)
        v = _size_gb(m.group(0)) if m else None
    return v


def _disk(text):
    v = _size_gb(_field(text, "storage", "hard", "disk", "space"))
    if v is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(gb|mb)\s*(?:of\s*)?(?:free\s*)?(?:available\s*)?"
                      r"(?:hard|hdd|disk|storage|space)", text, re.I)
        v = _size_gb(m.group(0)) if m else None
    return v


def split_min_rec(min_text, rec_text):
    """Some games put both blocks in 'minimum'; split them."""
    if not rec_text:
        m = re.search(r"(?im)^\s*recommended\s*:", min_text)
        if m:
            return min_text[:m.start()].strip(), min_text[m.end():].strip()
    return min_text, rec_text


def parse_requirements(min_text, rec_text):
    min_text, rec_text = split_min_rec(min_text, rec_text)
    return {
        "min_ram_gb":   _ram(min_text),
        "rec_ram_gb":   _ram(rec_text),
        "disk_gb":      _disk(min_text) or _disk(rec_text),
        "min_dx":       _dx(min_text),
        "min_gpu_tier": gpu_tier(min_text),
        "rec_gpu_tier": gpu_tier(rec_text),
        "min_quad":     needs_quad(min_text),
    }


# ── Machines and fit ─────────────────────────────────────────────────────────

MACHINES = {
    "x250": {
        "label": "X250", "gpu_tier": 1, "ram_gb": 16, "max_dx": 11, "quad": False,
        "desc": "ThinkPad X250: i5-5300U (2c/4t), Intel HD 5500, 16 GB, 1366×768, Omarchy",
        "small_screen": True,
    },
    "deck": {
        "label": "Deck", "gpu_tier": 3, "ram_gb": 16, "max_dx": 12, "quad": True,
        "desc": "Steam Deck: Zen 2 4c/8t, RDNA 2 8 CU, 16 GB shared, 1280×800, SteamOS",
        "small_screen": True,
    },
    "dmx300": {
        "label": "DMX300", "gpu_tier": 4, "ram_gb": 32, "max_dx": 12, "quad": True,
        "desc": "DMX300: Ryzen 5 5500 (6c/12t), GTX 1660 SUPER 6 GB, 32 GB, 500 GB Steam SSD, Fedora 44",
        "small_screen": False,
    },
}

TIER_LABELS = {
    0: "any card, DirectX 8 or older, GeForce 6/7",
    1: "Intel HD 4000-6000, GeForce 8800/9600, Radeon HD 2000-5000 (X250)",
    2: "GTX 460-650, GT 1030, Radeon HD 6000-7700, Intel UHD/Iris",
    3: "GTX 660-1050 Ti, Radeon R9, RX 460-560 (Steam Deck)",
    4: "GTX 970-1660, RX 470-590 (DMX300)",
    5: "GTX 1070-1080 Ti, RTX 20xx, RX 5000",
    6: "RTX 30xx and newer, RX 6000 and newer",
}

# Ordered best → worst; the order is also the sort order on the page.
FIT_LEVELS = ["great", "runs", "maybe", "no", "?"]
DECK_NAMES = {0: "", 1: "Unsupported", 2: "Playable", 3: "Verified"}


def fit(row, key):
    """(level, reasons) for one game on one machine."""
    m = MACHINES[key]
    why = []
    ov = row["ov_" + key] if "ov_" + key in row.keys() else None
    if ov:
        return ov, ["set by you"]

    if (row["proton_tier"] or "") == "borked" and not row["linux"]:
        return "no", ["ProtonDB: borked and no native Linux build"]

    if key == "deck" and row["deck_status"]:
        status = row["deck_status"]
        label = DECK_NAMES.get(status, "")
        if status == 3:
            return "great", ["Valve: Deck Verified"]
        if status == 2:
            return "runs", ["Valve: Deck Playable"]
        if status == 1:
            return "no", ["Valve: Deck Unsupported"]
        why.append(f"Valve: {label or 'not rated'}")

    ram, rec_ram = row["min_ram_gb"], row["rec_ram_gb"]
    gt, rgt = row["min_gpu_tier"], row["rec_gpu_tier"]
    if ram is None and gt is None:
        if row["steam_status"] == "delisted":
            return "?", why + ["delisted from the Steam store, no requirements; use Edit specs"]
        return "?", why + ["no parsable requirements"]

    level = "runs"
    if ram is not None and ram > m["ram_gb"]:
        return "no", why + [f"needs {ram:g} GB RAM"]
    if row["min_dx"] and row["min_dx"] > m["max_dx"]:
        return "no", why + [f"needs DirectX {row['min_dx']}"]
    if gt is not None:
        gap = gt - m["gpu_tier"]
        if gap >= 2:
            return "no", why + [f"min GPU tier {gt} vs {m['gpu_tier']}"]
        if gap == 1:
            level = "maybe"
            why.append(f"min GPU tier {gt}, one above {m['gpu_tier']}")
    else:
        level = "maybe"
        why.append("GPU requirement not parsed")
    if row["min_quad"] and not m["quad"]:
        level = "maybe" if level == "runs" else level
        why.append("min CPU wants 4+ cores")

    if level == "runs" and rgt is not None and rgt <= m["gpu_tier"] \
            and (rec_ram is None or rec_ram <= m["ram_gb"]):
        level = "great"
        why.append("meets recommended")
    elif level == "runs":
        why.append("meets minimum")

    if m["small_screen"] and row["deck_small_text"]:
        why.append("small text flagged by Valve")
    return level, why


def row_dict(row):
    """sqlite Row (games ⋈ game_specs) → plain dict for the page and exports."""
    d = dict(row)
    for k in ("categories", "genres", "tags", "g_tags", "g_genres"):
        if k in d:
            try:
                d[k] = json.loads(d[k] or "[]")
            except (TypeError, ValueError):
                d[k] = []
    # Prefer store genres/tags; fall back to the SteamSpy ones already in `games`.
    d["genres"] = d.get("genres") or d.get("g_genres") or []
    d["tags"] = d.get("tags") or d.get("g_tags") or []
    d["deck_label"] = DECK_NAMES.get(d.get("deck_status") or 0, "")
    d["delisted"] = d.get("steam_status") == "delisted"
    d["edited"] = bool(d.get("edited"))
    for key in MACHINES:
        lvl, why = fit(row, key)
        d[f"fit_{key}"] = lvl
        d[f"why_{key}"] = "; ".join(why)
    return d


NUM_FIELDS = ["min_ram_gb", "rec_ram_gb", "disk_gb", "min_dx", "min_gpu_tier", "rec_gpu_tier"]

# Effective value = your override if set, else fetched. f_* = fetched, o_* = yours.
JOIN_SQL = (
    "SELECT g.appid, g.name, g.playtime, g.tags AS g_tags, g.genres AS g_genres, "
    "g.positive, g.negative, s.release_date, s.win, s.mac, s.linux, s.categories, "
    "s.genres, s.tags, s.metacritic, s.min_text, s.rec_text, s.req_source, "
    + ", ".join(f"COALESCE(o.{f}, s.{f}) AS {f}, s.{f} AS f_{f}, o.{f} AS o_{f}" for f in NUM_FIELDS)
    + ", s.min_quad, s.steam_status, s.deck_status, s.deck_small_text, "
    "s.proton_tier, s.proton_conf, s.proton_total, "
    "o.fit_x250 AS ov_x250, o.fit_deck AS ov_deck, o.fit_dmx300 AS ov_dmx300, "
    "o.notes AS notes, (o.appid IS NOT NULL) AS edited "
    "FROM games g LEFT JOIN game_specs s ON s.appid = g.appid "
    "LEFT JOIN game_overrides o ON o.appid = g.appid "
)


def one_row(db_file, appid):
    conn = connect(db_file)
    r = conn.execute(JOIN_SQL + " WHERE g.appid = ?", (appid,)).fetchone()
    conn.close()
    return row_dict(r) if r else None


def save_override(db_file, appid, form):
    """Validate and store hand-entered values; all blank removes the override.
    Returns (ok, error message)."""
    vals = {}
    limits = {"min_ram_gb": (0, 512, float), "rec_ram_gb": (0, 512, float),
              "disk_gb": (0, 2048, float), "min_dx": (1, 12, int),
              "min_gpu_tier": (0, 6, int), "rec_gpu_tier": (0, 6, int)}
    for f, (lo, hi, typ) in limits.items():
        raw = str(form.get(f, "") or "").strip()
        if raw == "":
            vals[f] = None
            continue
        try:
            v = typ(float(raw)) if typ is int else float(raw)
        except ValueError:
            return False, f"{f}: not a number"
        if not lo <= v <= hi:
            return False, f"{f}: must be {lo}-{hi}"
        vals[f] = v
    for key in MACHINES:
        v = str(form.get(f"fit_{key}", "") or "").strip()
        if v and v not in FIT_LEVELS[:-1]:
            return False, f"fit_{key}: unknown rating"
        vals[f"fit_{key}"] = v or None
    notes = str(form.get("notes", "") or "").strip()[:2000]
    vals["notes"] = notes or None

    conn = connect(db_file)
    if all(v is None for v in vals.values()):
        conn.execute("DELETE FROM game_overrides WHERE appid = ?", (appid,))
    else:
        cols = list(vals)
        conn.execute(
            f"INSERT OR REPLACE INTO game_overrides (appid, {', '.join(cols)}, updated) "
            f"VALUES (?, {', '.join('?' * len(cols))}, datetime('now'))",
            (appid, *vals.values()))
    conn.commit()
    conn.close()
    return True, ""


def clear_override(db_file, appid):
    conn = connect(db_file)
    conn.execute("DELETE FROM game_overrides WHERE appid = ?", (appid,))
    conn.commit()
    conn.close()


def all_rows(db_file):
    conn = connect(db_file)
    rows = [row_dict(r) for r in conn.execute(JOIN_SQL + " ORDER BY g.name COLLATE NOCASE")]
    conn.close()
    return rows


EXPORT_COLS = [
    ("appid", "AppID"), ("name", "Name"), ("playtime_h", "Playtime h"),
    ("fit_x250", "X250"), ("fit_deck", "Deck"), ("fit_dmx300", "DMX300"),
    ("deck_label", "Deck rating"), ("deck_small_text", "Small text"),
    ("proton_tier", "ProtonDB"), ("linux", "Native Linux"),
    ("genres_s", "Genres"), ("tags_s", "Tags"), ("categories_s", "Categories"),
    ("min_ram_gb", "Min RAM GB"), ("rec_ram_gb", "Rec RAM GB"), ("disk_gb", "Disk GB"),
    ("min_dx", "Min DirectX"), ("min_gpu_tier", "Min GPU tier"), ("rec_gpu_tier", "Rec GPU tier"),
    ("release_date", "Released"), ("edited", "Edited by you"), ("delisted", "Delisted"),
    ("notes", "My notes"), ("min_text", "Minimum"), ("rec_text", "Recommended"),
    ("why_x250", "X250 why"), ("why_deck", "Deck why"), ("why_dmx300", "DMX300 why"),
]


def export_value(d, key):
    if key == "playtime_h":
        return round((d.get("playtime") or 0) / 60, 1)
    if key.endswith("_s"):
        return ", ".join(d.get(key[:-2]) or [])
    v = d.get(key)
    if key in ("linux", "deck_small_text", "edited", "delisted"):
        return "yes" if v else ""
    return "" if v is None else v
