# config.py
# ─────────────────────────────────────────────────────────────
# All constants, sport IDs, API URLs, environment configuration
# ─────────────────────────────────────────────────────────────

import json
import os

# ── Mode ──
MODE = os.getenv("BET_MODE", "DEV").upper()
print(MODE)

# ── Credentials per mode ──
if MODE == "PROD":
    LOGIN_URL = "https://betwar.ag/"
    MAIN_URL = "https://betwar.ag/"
    USERNAME = "YO228"
    PASSWORD = "test123"
    TELEGRAM_CHAT_ID = "-4855794043"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS (Betwar)")
else:
    LOGIN_URL = "https://betwar.ag/"
    MAIN_URL = "https://betwar.ag/"
    USERNAME = "YO228"
    PASSWORD = "test123"
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY (Betwar)")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── Betwar API URLs ──
ADD_BET_URL = "/player-api/api/wager/AddBet/"
SCHEDULES_URL = "/player-api/api/wager/schedules/S/0"
SAVE_BET_URL = "/player-api/api/wager/SaveBet/"
CONFIRM_BET_URL = "/player-api/api/wager/confirmBet/"

# ── Sport IDs ──
# Board map verified live against betwar.ag on 2026-08-04 (per-IdSport probe of
# /player-api/api/wager/schedules). Betwar shares ParadiseWager's DGS numeric
# space with two house differences:
#   - main MLB board is 1 ("MLB"); 3 is "MLB - All Star Game" here, so MLBS=2
#     (the secondary "MLB" board) instead of 3.
#   - 170/171 are the combat-event boards (currently "UFC Fight Night"/"UFC-329"),
#     so UFC and BOXING both resolve to them.
# No golf board found in the 1-60 + known-IDs sweep — discover via
# /api/debug-schedules and add through the SPORT_IDS_BW env override if needed.
SPORT_IDS = {
    "NBAs": 25,
    "NBA-PLAYOFFS": 526,
    "1H-NBA-PLAYOFFS": {"IdSport": 526, "Period": 1},
    "WNBAs": 51,
    "1H-WNBA": {"IdSport": 51, "Period": 1},
    "NCAA": 41,
    "NCAAMM": 39,
    "NCAAA": 368,
    "NCAANIT": 372,
    "NHL-REG": 339,
    "NHL-PLAYOFFS": 527,
    "BOXINGS": 171,
    "BOXINGFN": 170,
    "UFC": [170, 171],
    "MLBS1": 1,
    "MLBS": 2,
    "MLBTF": 13,
    "MLBSLPF": 8,
    "MLBL": 15,
    "MLBF": [12, 11],
    # DGS rotates tennis between two sub-type boards: "A16" (Men=177, Women=179)
    # and "B16" (Men=178, Women=181). Only one carries the live games at a time,
    # so fetch BOTH rotations and merge — otherwise every tennis bet fails with
    # NO MATCH FOUND whenever DGS flips boards. (Verified on betwar: 178 live
    # with 15 games while 177 was empty.)
    "ATP": [177, 178],
    "WTA": [179, 181],
    "1H-NBA": {"IdSport": 25, "Period": 1},
    "F5-MLB": {"IdSport": 1, "Period": 1},
    "WORLD-CUP": 232,
}

# ── Soccer (1X2) ──
# The seeder sends sport_name "WORLD-CUP" (fourcaster league code) on soccer
# layoffs, with team home/visitor/draw. IdSport 232 verified against a live
# schedules capture (sc.l "FIFA - World Cup", 3-way games with a Draw row at
# ts[2]). Other soccer leagues (e.g. CHAMPIONS-LEAGUE) need their IdSport
# discovered via /api/debug-schedules and added here or via the SPORT_IDS_BW
# env override, e.g.: SPORT_IDS_BW='{"CHAMPIONS-LEAGUE": <IdSport>}'.

SPORT_ALIASES = {
    "NBA": ["NBA-PLAYOFFS", "NBAs"],
    "1H-NBA": ["1H-NBA", "1H-NBA-PLAYOFFS"],
    "WNBA": ["WNBAs"],
    "NHL": ["NHL-REG", "NHL-PLAYOFFS"],
    "NCAAB": ["NCAA", "NCAAA", "NCAAMM", "NCAANIT"],
    "BOXING": ["BOXINGS", "BOXINGFN"],
    "UFCMMA": ["UFC"],
    "MMA": ["UFC"],
    "MLB": ["MLBS1","MLBS", "MLBTF", "MLBSLPF", "MLBL", "MLBF"],
    "WORLD-CUP": ["WORLD-CUP"],
    "CHAMPIONS-LEAGUE": ["CHAMPIONS-LEAGUE"],
}

# Environment overrides for sport IDs
try:
    _sport_ids_override = os.environ.get("SPORT_IDS_BW")
    if _sport_ids_override:
        SPORT_IDS.update(json.loads(_sport_ids_override))
        print(f"📋 Sport IDs overridden: {SPORT_IDS}")
except Exception:
    pass

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %
