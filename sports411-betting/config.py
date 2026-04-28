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
    LOGIN_URL = "https://be.sports411.ag/en/logout/"
    MAIN_URL = "https://be.sports411.ag/en/sports/basketball/nba/game-lines/"
    USERNAME = "95863"
    PASSWORD = ':iA0!9n"64T8'
    USER_ID = os.getenv("USER_ID", "5273058")
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS")
else:
    LOGIN_URL = "https://be.sports411.ag/en/logout/"
    MAIN_URL = "https://be.sports411.ag/en/sports/basketball/nba/game-lines/"
    USERNAME = "95863"
    PASSWORD = ':iA0!9n"64T8'
    USER_ID = os.getenv("USER_ID", "5273058")
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── Sports411 API URLs ──
SCHEDULE_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/GetSchedule"
WAGER_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/SendBets"
SETRT_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/SetRt"
GETMAXRISK_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/GetMaxRiskAsync"
USEFREEPLAYS_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/UseFreePlays"

# ── League IDs (LeaguesIdList values) ──
# NBA game lines = "3", NBA 1st halves = "202"
SPORT_VALUES = {
    "NBA": "3",
    "NHL": "7",
    "MLB": "5",
    "ATP": "15961",
    "WTA": "15958",
}

SPORT_ALIASES = {
}

# ── Sport metadata ──
SPORT_META = {
    "NBA": {"categoryDesc": "BASKETBALL", "idspt": "NBA", "IdRealSport": 7},
    "1H-NBA": {"categoryDesc": "BASKETBALL", "idspt": "NBA", "IdRealSport": 7},
}

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %