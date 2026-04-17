# config.py
# ─────────────────────────────────────────────────────────────
# All constants, sport configs, API URLs, environment configuration
# ─────────────────────────────────────────────────────────────

import json
import os

# ── Mode ──
MODE = os.getenv("BET_MODE", "DEV").upper()
print(MODE)

# ── Credentials per mode ──
if MODE == "PROD":
    LOGIN_URL = "https://betamapola.com/index.php"
    MAIN_URL = "https://betamapola.com/"
    USERNAME = "PC8345"
    PASSWORD = "casterstst"
    TELEGRAM_CHAT_ID = "-4821594350"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS (Amapola)")
else:
    LOGIN_URL = "https://betamapola.com/index.php"
    MAIN_URL = "https://betamapola.com/"
    USERNAME = "PC8345"
    PASSWORD = "casterstst"
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY (Amapola)")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── Amapola API URLs ──
OFFERING_URL = "https://betamapola.com/sports/Api/Offering.asmx/GetSportOffering"
SAVE_BET_URL = "/player-api/api/wager/SaveBet/"
CONFIRM_BET_URL = "/player-api/api/wager/confirmBet/"

# ── Sport configs for Amapola GetSportOffering API ──
SPORT_CONFIGS = {
    "NBA": {"sportType": "Basketball", "sportSubType": "NBA"},
    "NCAAB": {"sportType": "Basketball", "sportSubType": "College Basketball"},
    "NBA_PROPS": {"sportType": "Basketball", "sportSubType": "Nba-Player Props"},
    "NBA_PROPS": {"sportType": "Basketball", "sportSubType": "Nba-Player Props"},
    "MLB_PROPS": {"sportType": "Baseball", "sportSubType": "Mlb-Player Props"},
    "NHL": {"sportType": "Hockey", "sportSubType": "NHL"},
    "UFC": {"sportType": "Fighting", "sportSubType": "UFC"},
}

SPORT_ALIASES = {}

# Environment overrides for sport configs
try:
    _sport_configs_override = os.environ.get("SPORT_CONFIGS_BA")
    if _sport_configs_override:
        SPORT_CONFIGS.update(json.loads(_sport_configs_override))
        print(f"📋 Sport configs overridden: {SPORT_CONFIGS}")
except Exception:
    pass

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %
