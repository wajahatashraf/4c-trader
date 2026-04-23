# config.py
# ─────────────────────────────────────────────────────────────
# All constants, sport values, API URLs, environment configuration
# ─────────────────────────────────────────────────────────────

import os

# ── Mode ──
MODE = os.getenv("BET_MODE", "DEV").upper()
print(MODE)

# ── Credentials per mode ──
if MODE == "PROD":
    LOGIN_URL = "https://betwar.com/Logins/039/sites/betwar/index.aspx"
    MAIN_URL = "https://betwar.com/Player/main.aspx"
    USERNAME = "aim22"
    PASSWORD = "aim22"
    TELEGRAM_CHAT_ID = "-4855794043"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS")
else:
    LOGIN_URL = "https://betwar.com/Logins/039/sites/betwar/index.aspx"
    MAIN_URL = "https://betwar.com/Player/main.aspx"
    USERNAME = "aim22"
    PASSWORD = "aim22"
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── BetWar API URLs ──
LINES_URL = "https://betwar.com/Player/app/services/linesAJX.aspx/GetLines"
WAGER_URL = "https://betwar.com/Player/app/services/wageringAJX.aspx/ProcessWagers"

# ── Sport Values ──
SPORT_VALUES = {
    "NBA": "9,9/0,1",
    "1H-NBA": "9,9/0,2",
    "MLB": "7,7/0,1",
    "F5-MLB": "7,7/0,8",
    "NHLS": "11,11/0,1",
    "NHL-OT": "15,15/0,1",
    "ATP_SINGLES": "485,485/0,1",
    "WTA_SINGLES": "487,487/0,1",
    "UFC": "221,221/0,1",
    "GOLF": "250,250/0,1",
}

SPORT_ALIASES = {
    "NHL": ["NHLS", "NHL-OT"],
    "UFCMMA": ["UFC"],
    "MMA": ["UFC"],
    "ATP": ["ATP_SINGLES"],
    "WTA": ["WTA_SINGLES"],
}

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %

# ── 4casters (scraper destination) ──
FOURCASTERS_URL = "https://api.4casters.io/lines/json/saveLine"
FOURCASTERS_USERNAME = "betwar"
FOURCASTERS_PASSWORD = "nDrFGj)426+p"