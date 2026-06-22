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
ADD_TO_WAGER_URL = "https://betamapola.com/sports/Api/Betting.asmx/AddToWager"
PROCESS_TICKET_URL = "https://betamapola.com/sports/Api/Betting.asmx/ProcessTicket"

# ── Sport configs for Amapola GetSportOffering API ──
SPORT_CONFIGS = {
    "NBA": {"sportType": "Basketball", "sportSubType": "NBA"},
    "WNBA": {"sportType": "Basketball", "sportSubType": "WNBA"},
    "NCAAB": {"sportType": "Basketball", "sportSubType": "College Basketball"},
    # MLB / WNBA / F5-MLB sub-types verified against bone.ag GetSportOffering
    # (same DGS GBSWebLibs stack), live 2026-05-30. F5-MLB shares the MLB
    # sub-type but lives on PeriodNumber=1; game_matcher filters on period and
    # bet_placer forwards it, so the F5 row (not full game) is the one bet.
    "MLB": {"sportType": "Baseball", "sportSubType": "MLB", "period": 0},
    "F5-MLB": {"sportType": "Baseball", "sportSubType": "MLB", "period": 1},
    "NBA_PROPS": {"sportType": "Basketball", "sportSubType": "Nba-Player Props"},
    "MLB_PROPS": {"sportType": "Baseball", "sportSubType": "Mlb-Player Props"},
    "NHL": {"sportType": "Hockey", "sportSubType": "NHL"},
    "UFC": {"sportType": "Fighting", "sportSubType": "UFC"},
    # Soccer — World Cup label verified against betamapola GetSportOffering
    # request: sportType="Soccer", sportSubType="Fifa World Cup". Champions
    # League / International Friendlies labels are best-guesses copied from
    # bone.ag (same DGS GBSWebLibs ASMX stack); override via SPORT_CONFIGS_BA
    # env var if betamapola uses different sub-type strings.
    "WORLD-CUP": {"sportType": "Soccer", "sportSubType": "Fifa World Cup"},
    "CHAMPIONS-LEAGUE": {
        "sportType": "Soccer",
        "sportSubType": "Concacaf Champions League",
    },
    "INTERNATIONAL-FRIENDLIES": {
        "sportType": "Soccer",
        "sportSubType": "International Friendlies",
    },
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