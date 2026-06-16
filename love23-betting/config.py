# config.py
# ─────────────────────────────────────────────────────────────
# Constants, league IDs, API URLs, environment configuration
# ─────────────────────────────────────────────────────────────

import json
import os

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
}

SPORT_ALIASES = {}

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

# Environment overrides
try:
    _league_override = os.environ.get("LEAGUE_CONFIGS_L23")
    if _league_override:
        LEAGUE_CONFIGS.update(json.loads(_league_override))
        print(f"📋 League configs overridden: {LEAGUE_CONFIGS}")
except Exception:
    pass

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30
RAM_CHECK_INTERVAL = 1200
RAM_CRITICAL = 85