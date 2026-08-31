# config.py
# ─────────────────────────────────────────────────────────────
# Constants, league IDs, API URLs, environment configuration
# ─────────────────────────────────────────────────────────────

import json
import os
import re

# ── Mode ──
MODE = os.getenv("BET_MODE", "DEV").upper()
print(MODE)

if MODE == "PROD":
    USERNAME = os.getenv("PROD_USERNAME", "db5999")
    PASSWORD = os.getenv("PROD_PASSWORD", "paigow")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "-4648079496")
    print(f"🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS (Love23) — user: {USERNAME}")
else:
    USERNAME = os.getenv("DEV_USERNAME", "test001")
    PASSWORD = os.getenv("DEV_PASSWORD", "77889900")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "-5256864361")
    print(f"🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY (Love23) — user: {USERNAME}")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── API URLs ──
WAGER_BASE_URL = "https://api.love23.bet"
SCHEDULE_PATH = "/v1/sports/schedule"

# ── League IDs ──
LEAGUE_CONFIGS = {
    "NCAABM": "4",
    "NCAABL": "1096",
    "NCAABK1H": "98",
    "NCAABK2H": "99",
    "NBA": "3",
    "NBA1H": "94",
    "NBA2H": "95",
    "NBALW": "1089",
    "NBAPTP": "4021",
    "NBAPTA": "4022",
    "NBAPTB": "4023",
    "NBAPT3": "4024",
    "NBAPRA": "4025",
    "NHL":    "7",
    "MLB":    "5",
    "MLB1H":  "41",
    "MLBLW": "47",
    "MMA":    "2043",
    # Soccer 3-way (moneyline1x2). The seeder sends sport_name="WORLD-CUP"
    # (= core-api league code), which must resolve to the Love23 league id so
    # fetch_live_games scopes the schedule to soccer. Verified id 1873.
    "WORLD-CUP": "1873",
    # College football. Verified on atl123 2026-08-28: the book's only
    # football row is idLeague 2 ("NCAA" / "NCAA FOOTBALL", idSport CFB).
    # Extra boards the book turns on later are appended at runtime by
    # update_ncaaf_in_league_configs — see the NCAAF section below.
    "NCAAF": "2",
}

# sport_name → LEAGUE_CONFIGS keys to fetch. core-api's college-football
# leagues (NCAAF, NCAAF-EXTRAS) all live on the same Love23 boards.
SPORT_ALIASES = {
    "NCAAF-EXTRAS": ["NCAAF"],
}

# ── Tennis Auto-Discovery ──
# Patterns to match in league descriptions (case-insensitive)
# Each: (substring_to_match, tag_name_for_league_configs)
TENNIS_PATTERNS = [
    ("ATP SINGLES", "ATP_SINGLES"),
    ("WTA SINGLES", "WTA_SINGLES"),
]

# Daily refresh time: 8:30 AM Central Time
TENNIS_REFRESH_HOUR = 8
TENNIS_REFRESH_MINUTE = 30


def discover_tennis_leagues(api_client) -> dict:
    """
    Hit /v1/sports/leagues, find all ATP SINGLES and WTA SINGLES leagues,
    and return {tag_name: comma_separated_league_ids}.

    Multiple leagues can match the same tag (e.g. two ATP SINGLES tournaments),
    so we combine their IDs with commas.
    """
    discovered = {}  # tag → list of ids
    try:
        all_leagues = api_client.leagues()
        for lg in all_leagues:
            row = (lg.get("rowDescription") or "").upper()
            if row != "TENNIS":
                continue

            desc = (lg.get("leagueDescription") or "").upper().strip()
            lid = lg.get("idLeague")
            if not lid:
                continue

            for pattern, tag in TENNIS_PATTERNS:
                if pattern in desc:
                    if tag not in discovered:
                        discovered[tag] = []
                    discovered[tag].append(str(lid))
                    print(f"🎾 Discovered: {desc} (ID: {lid}) → {tag}")
                    break

        if not discovered:
            print("🎾 No ATP/WTA SINGLES leagues found")
        else:
            print(f"🎾 Tennis tags discovered: {list(discovered.keys())}")

    except Exception as e:
        print(f"⚠️ Tennis discovery error: {e}")

    # Convert lists to comma-separated strings
    return {tag: ",".join(ids) for tag, ids in discovered.items()}


def update_tennis_in_league_configs(api_client):
    """
    Discover tennis leagues and update LEAGUE_CONFIGS in place.
    Only removes old entries if discovery succeeds — prevents
    losing tennis leagues when the API times out.
    """
    # Discover first, BEFORE removing old entries
    tennis = discover_tennis_leagues(api_client)

    if not tennis:
        print("🎾 Discovery returned nothing — keeping existing tennis entries in LEAGUE_CONFIGS")
        return {}

    # Discovery succeeded — now safe to remove old and replace
    for tag in [t for _, t in TENNIS_PATTERNS]:
        LEAGUE_CONFIGS.pop(tag, None)

    LEAGUE_CONFIGS.update(tennis)
    print(f"🎾 LEAGUE_CONFIGS updated with tennis: { {k: v for k, v in tennis.items()} }")
    return tennis

# ── NCAAF (college football) Auto-Discovery ──
# Wired 2026-08-28: NCAAF is enabled on the atl123 account (4h-to-post window,
# $10k ML/spread, $5k total — the scraper publishes those; this side just has
# to find the game).
#
# The verified board is hardcoded above (Love23's id space is NOT
# Paradise/betwar's — 98/99 are NCAAB halves here). The leagues list is
# per-player, so when the book turns on more football boards for this
# account (extra, bowls, playoffs) the scraper starts publishing their games
# under NCAAF and this side must fetch them too: ncaaf_leagues_from finds
# them by label and update_ncaaf_in_league_configs APPENDS their ids to
# LEAGUE_CONFIGS["NCAAF"]. It never removes the verified id. A pin
# (LOVE23_NCAAF_LEAGUE_IDS, or NCAAF via LEAGUE_CONFIGS_L23) replaces the set
# and disables discovery.
#
# Keep NCAAF_SPORT / ncaaf_leagues_from in sync with love23-scraper/helper.py.

NCAAF_SPORT = "NCAAF"
NCAAF_LEAGUE_IDS = os.getenv("LOVE23_NCAAF_LEAGUE_IDS", "").strip()
NCAAF_REDISCOVER_S = 6 * 3600        # look for newly enabled football boards

_NCAAF_EXCLUDE = re.compile(
    r"\b(1H|2H|1ST|2ND|3RD|4TH|HALF|HALVES|QUARTERS?|Q[1-4]|PROPS?|FUTURES?|LIVE|"
    r"TEAM TOTALS?|ALT|ALTERNATE|ALTERNATES|SPECIALS?|WIN TOTALS?|SEASON|"
    r"PARLAYS?|TEASERS?|AWARDS?|HEISMAN|PLAYERS?|IN[- ]PLAY)\b"
)


def ncaaf_leagues_from(leagues) -> dict:
    """
    Pick the college-football GAME boards out of a /v1/sports/leagues list.

    Returns {idLeague: label}. A league qualifies when its row is a football
    row, any of row / leagueDescription / shortDescription / idSport says
    COLLEGE / NCAA / CFB (the live row is desc "NCAA", short "NCAA FOOTBALL",
    idSport "CFB"), and the descriptions do not name a derivative market
    (halves, quarters, props, futures, live, team totals, ...). Empty when
    nothing matches.
    """
    found = {}
    for lg in leagues or []:
        if not isinstance(lg, dict):
            continue
        row = (lg.get("rowDescription") or "").upper().strip()
        desc = (lg.get("leagueDescription") or "").upper().strip()
        short = (lg.get("shortDescription") or "").upper().strip()
        id_sport = (lg.get("idSport") or "").upper().strip()
        lid = lg.get("idLeague")
        if not lid or "FOOTBALL" not in row:
            continue
        haystack = f"{row} {desc} {short} {id_sport}"
        if not any(k in haystack for k in ("COLLEGE", "NCAA", "CFB")):
            continue
        if _NCAAF_EXCLUDE.search(f"{desc} {short}"):
            continue
        try:
            found[int(lid)] = lg.get("leagueDescription") or lg.get("shortDescription") or desc
        except (TypeError, ValueError):
            continue
    return found


def update_ncaaf_in_league_configs(api_client) -> bool:
    """
    Append any newly listed college-football board to LEAGUE_CONFIGS["NCAAF"]
    (comma-joined, like tennis). Returns True when something was added.

    Additive on purpose: an API hiccup or an unrecognised label must never
    un-map the verified board. A pinned value (env) is never touched.
    """
    if NCAAF_PINNED:
        return False

    try:
        leagues = api_client.leagues()
    except Exception as e:
        print(f"⚠️ NCAAF discovery error: {e}")
        return False

    found = ncaaf_leagues_from(leagues)
    current = [p for p in LEAGUE_CONFIGS.get(NCAAF_SPORT, "").split(",") if p.strip()]
    new_ids = [lid for lid in sorted(found) if str(lid) not in current]
    if not new_ids:
        return False

    for lid in new_ids:
        print(f"🏈 New football board on the book: {found[lid]} (ID: {lid}) → {NCAAF_SPORT}")
    LEAGUE_CONFIGS[NCAAF_SPORT] = ",".join(current + [str(lid) for lid in new_ids])
    print(f"🏈 LEAGUE_CONFIGS[{NCAAF_SPORT}] = {LEAGUE_CONFIGS[NCAAF_SPORT]}")
    return True


# Environment overrides
_l23_override: dict = {}
try:
    _league_override = os.environ.get("LEAGUE_CONFIGS_L23")
    if _league_override:
        _l23_override = json.loads(_league_override)
        LEAGUE_CONFIGS.update(_l23_override)
        print(f"📋 League configs overridden: {LEAGUE_CONFIGS}")
except Exception:
    _l23_override = {}

if NCAAF_LEAGUE_IDS:
    LEAGUE_CONFIGS[NCAAF_SPORT] = ",".join(
        p.strip() for p in NCAAF_LEAGUE_IDS.split(",") if p.strip()
    )
    print(f"🏈 NCAAF leagues pinned via LOVE23_NCAAF_LEAGUE_IDS: {LEAGUE_CONFIGS[NCAAF_SPORT]}")

# Pinned either way (dedicated var or the generic override) → discovery stays out of it.
NCAAF_PINNED = bool(NCAAF_LEAGUE_IDS) or NCAAF_SPORT in _l23_override

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30
RAM_CHECK_INTERVAL = 1200
RAM_CRITICAL = 85