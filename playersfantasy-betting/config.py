# config.py
# ─────────────────────────────────────────────────────────────
# All constants, sport values, API URLs, environment configuration
# for PlayerFantasy bet placement
# ─────────────────────────────────────────────────────────────

import os

# ── Mode ──
MODE = os.getenv("BET_MODE", "DEV").upper()
print(f"🔧 PF Bet Placer MODE: {MODE}")

# ── PF Credentials ──
PF_BASE_URL = "https://engine.playersfantasy.ag"
PF_LOGIN_URL = f"{PF_BASE_URL}/"
PF_SPORTS_URL = f"{PF_BASE_URL}/wager/CreateSports.aspx"
PF_WAGER_URL = f"{PF_BASE_URL}/wager/CreateWager.aspx"
PF_CONFIRM_URL = f"{PF_BASE_URL}/wager/ConfirmWager.aspx"

PF_USERNAME = "Gx810"
PF_PASSWORD = "aweedz"

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)

if MODE == "PROD":
    TELEGRAM_CHAT_ID = "-5109728383"
    print("🔴 PF BET PLACER RUNNING IN PRODUCTION MODE - REAL MONEY BETS")
else:
    TELEGRAM_CHAT_ID = "-5109728383"
    print("🟡 PF BET PLACER RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY")

FAILED_BET_CHAT_ID = "-5058177587"

# ── League Configs ──
# {friendly_name: (league_id, continue_button_section)}
PF_SPORT_LEAGUES = {
    # BASEBALL section (idx 3)
    "MLB":           ("5",     3),
    "MLB_1H":        ("765",   3),
    "MLB_ALT_RL":    ("20663", 3),
    "MLB_ALT_TOT":   ("25469", 3),
    # BASEBALL PROPS section (idx 4)
    "MLB_K":         ("20662", 4),
    "MLB_BASES":     ("20695", 4),
    "MLB_OUTS":      ("21191", 4),
    # BASKETBALL section (idx 6)
    "NBA":           ("3",     6),
    "NBA_1H":        ("122",   6),
    "NBA_ALT":       ("25037", 6),
    "NCAABM":        ("4",     6),
    # HOCKEY section (idx 9)
    "NHL":           ("7",     9),
    # ULTIMATE FIGHTING section (idx 13)
    "MMA":           ("70",    13),
}

# Sport name → league_id mapping for quick lookup
SPORT_TO_LEAGUE_ID = {name: lid for name, (lid, _) in PF_SPORT_LEAGUES.items()}

# Sport name → section index
SPORT_TO_SECTION = {name: idx for name, (_, idx) in PF_SPORT_LEAGUES.items()}

# Grouped by section for batch fetching
PF_SECTION_GROUPS = {}
for _key, (_lid, _idx) in PF_SPORT_LEAGUES.items():
    PF_SECTION_GROUPS.setdefault(_idx, []).append((_key, _lid))

# Sport aliases (map generic name to PF league keys)
SPORT_ALIASES = {
    "NHL": ["NHL"],
    "NBA": ["NBA", "NBA_1H", "NBA_ALT"],
    "MLB": ["MLB", "MLB_1H", "MLB_ALT_RL", "MLB_ALT_TOT"],
    "NCAABM": ["NCAABM"],
    "MMA": ["MMA"],
}

# ── Bet limits ──
# PF rejects online wagers under $25 ("Minimum Wager Online not reached.
# Your Current Wager Limit is 25 USD"), so sub-minimum requests are skipped
# up front instead of burning a full place attempt the book will refuse.
MIN_BET_AMOUNT = float(os.getenv("PF_MIN_BET_AMOUNT", "25"))

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %
