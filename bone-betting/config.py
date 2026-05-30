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
# bone.ag uses the DGS GBSWebLibs ASMX stack (same family as betamapola.com).
# Real values come from environment; the placeholder defaults are intentionally
# obviously-fake so a missing-env deploy fails loudly instead of betting blind.
if MODE == "PROD":
    LOGIN_URL = "https://bone.ag/"
    MAIN_URL = "https://bone.ag/"
    USERNAME = os.getenv("BONE_USERNAME", "REPLACE_ME_PROD")
    PASSWORD = os.getenv("BONE_PASSWORD", "REPLACE_ME_PROD")
    TELEGRAM_CHAT_ID = os.getenv("BONE_TELEGRAM_CHAT_ID", "-4987353242")
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS (Bone)")
else:
    LOGIN_URL = "https://bone.ag/"
    MAIN_URL = "https://bone.ag/"
    USERNAME = os.getenv("BONE_USERNAME", "REPLACE_ME_DEV")
    PASSWORD = os.getenv("BONE_PASSWORD", "REPLACE_ME_DEV")
    TELEGRAM_CHAT_ID = os.getenv("BONE_TELEGRAM_CHAT_ID", "-4987353242")
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY (Bone)")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-4987353242"

# ── bone.ag API URLs (DGS GBSWebLibs ASMX) ──
OFFERING_URL = "https://bone.ag/sports/Api/Offering.asmx/GetSportOffering"
ADD_TO_WAGER_URL = "https://bone.ag/sports/Api/Betting.asmx/AddToWager"
PROCESS_TICKET_URL = "https://bone.ag/sports/Api/Betting.asmx/ProcessTicket"

# ── Sport configs for bone.ag GetSportOffering API ──
# Initial values mirror Amapola; verify sportType/sportSubType strings against
# the live bone.ag offering response before placing real bets. Override via the
# SPORT_CONFIGS_BONE env var for any league that needs adjustment.
#
# Apex pushes lines for: MLB, F5-MLB, MLB-SERIES, NBA, 1H-NBA, NBA-SERIES,
# WNBA, NHL, NHL-SERIES, NCAAB, CHAMPIONS-LEAGUE, WORLD-CUP.
SPORT_CONFIGS = {
    "MLB": {"sportType": "Baseball", "sportSubType": "MLB"},
    "F5-MLB": {"sportType": "Baseball", "sportSubType": "MLB - 1st 5 Innings"},
    "MLB-SERIES": {"sportType": "Baseball", "sportSubType": "MLB - Series"},
    "NBA": {"sportType": "Basketball", "sportSubType": "NBA"},
    "1H-NBA": {"sportType": "Basketball", "sportSubType": "NBA - 1st Half"},
    "NBA-SERIES": {"sportType": "Basketball", "sportSubType": "NBA - Series"},
    "WNBA": {"sportType": "Basketball", "sportSubType": "WNBA"},
    "NCAAB": {"sportType": "Basketball", "sportSubType": "College Basketball"},
    "NHL": {"sportType": "Hockey", "sportSubType": "NHL"},
    "NHL-SERIES": {"sportType": "Hockey", "sportSubType": "NHL - Series"},
    "CHAMPIONS-LEAGUE": {
        "sportType": "Soccer",
        "sportSubType": "UEFA Champions League",
    },
    "WORLD-CUP": {"sportType": "Soccer", "sportSubType": "FIFA World Cup"},
}

SPORT_ALIASES = {}

# Environment overrides for sport configs
try:
    _sport_configs_override = os.environ.get("SPORT_CONFIGS_BONE")
    if _sport_configs_override:
        SPORT_CONFIGS.update(json.loads(_sport_configs_override))
        print(f"📋 Sport configs overridden: {SPORT_CONFIGS}")
except Exception:
    pass

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %
