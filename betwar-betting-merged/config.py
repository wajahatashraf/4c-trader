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

# ── Football boards ──
# Verified live against betwar.ag on 2026-08-17 by probing /api/debug-schedules
# for every IdSport in 60–135 (the football block) and reading back sc.l. Betwar
# numbers football exactly like ParadiseWager — same IdSports, same labels — even
# though the two books differ elsewhere (main MLB is board 1 here, not 3; 170/171
# are the combat boards).
#
# These are the straight-bet GAME boards. Everything else in the football space is
# props, futures, live-quarters, high-school, CFL, USFL or Arena — e.g. 75 "NFL -
# Alternate Lines", 83 "NFL - Super Bowl LX", 106 "College Football - Playoff &
# Win Totals", 128 "NCAAFB -- LIVE QUARTERS" — and never carries a game we would
# lay off. Games counted on the boards below are what betwar showed at probe time.
#
#   70  NFL                      (empty — the generic regular-season board)
#   72  NFL - Preseason          (empty at probe time)
#   74  NFL - Week 1             (16 games live)
#   408 NFL - Playoffs           (empty until January)
_NFL_BOARDS = (70, 72, 74, 408)
#   98  College Football         (12 games live)
#   99  College Football - Extra (empty)
#   378 College Football - FCS   (empty)
#   397 College Football - Bowls (empty until December)
#   398 College Football - Playoffs (empty until December)
#   490 College Football - Early Extra (empty)
_NCAAF_BOARDS = (98, 99, 378, 397, 398, 490)
# The named-but-empty boards are listed up front on purpose: an empty board costs
# one block in a call we already make, while a missing one is a NO MATCH at
# exactly the season boundary where it hurts.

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
    # ── Football ──
    # All of a league's boards go in ONE key: a list value is a single schedules
    # call (one sport block comes back per entry) and match_game keys on `gn` — a
    # unique game id, with no rotation fallback on this platform — so extra boards
    # in the pool cost nothing and can never mis-match. That is what lets these
    # lists stay season-agnostic, which is the point: fourcasterapi#825 silently
    # dropped every Paradise preseason line for a year because someone pruned the
    # football lookup "for the season we're in". Empty boards return an empty
    # block, harmlessly.
    "NFLS": list(_NFL_BOARDS),
    "NCAAFB": list(_NCAAF_BOARDS),
    # 1st-half football: same boards, Period=1, same idea as 1H-NBA. Single-entry
    # Period=1 calls are proven on betwar (F5-MLB, IdSport 1 Period 1) and the API
    # handles each list entry independently, so one mixed call covers every board.
    # ⚠️ Not confirmed against a live 1H football game on this book — re-probe
    # when halves are posted: /api/debug-schedules?idSport=72&period=1
    "1H-NFLS": [{"IdSport": i, "Period": 1} for i in _NFL_BOARDS],
    "1H-NCAAFB": [{"IdSport": i, "Period": 1} for i in _NCAAF_BOARDS],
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
    # Football. Keys on the left are the 4casters league codes the seeder sends as
    # bet_to_place.sport_name (place/betwar_validation.go sets it from
    # userReference.sugarfreeLeague = the game's 4casters league), so they must
    # match internal/leagues/leagues.go exactly: NFL, NFL-PRESEASON, NCAAF,
    # NCAAF-EXTRAS, and the 1H- derivatives from core-api's HALF_LEAGUES.
    # NFL and NFL-PRESEASON deliberately resolve to the same board list — see the
    # NFLS comment above.
    "NFL": ["NFLS"],
    "NFL-PRESEASON": ["NFLS"],
    "NCAAF": ["NCAAFB"],
    "NCAAF-EXTRAS": ["NCAAFB"],
    "1H-NFL": ["1H-NFLS"],
    "1H-NFL-PRESEASON": ["1H-NFLS"],
    "1H-NCAAF": ["1H-NCAAFB"],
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
