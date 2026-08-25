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


# ═══════════════════════════════════════════════════════════════
#  ODDS PUBLISHER (the "odds creator")
# ═══════════════════════════════════════════════════════════════
# This process is both the betting server AND the source of BETWAR odds.
#
# Why in-process rather than a sibling service: the deploy path is
# `gcloud compute instances update-container`, which runs exactly one
# container per VM, so "same VM" means "same image". Sharing the process also
# means one Chrome and one betwar.ag login instead of two competing sessions
# on account YO228.
#
# The publisher yields to bet placement (see odds_publisher.py) so a polling
# loop can never sit in front of a layoff waiting on the shared driver lock.

ODDS_PUBLISHER_ENABLED = os.getenv("ODDS_PUBLISHER_ENABLED", "true").lower() == "true"

# 4casters saveLine target. The `betwar` API user is what marks these lines
# as book=BETWAR downstream.
FOURCASTERS_URL = os.getenv(
    "FOURCASTERS_URL", "https://api.4casters.io/lines/json/saveLine"
)
FOURCASTERS_USERNAME = os.getenv("FOURCASTERS_USERNAME", "betwar")
FOURCASTERS_PASSWORD = os.getenv("FOURCASTERS_PASSWORD", "nDrFGj)426+p")

# ── Board map ────────────────────────────────────────────────
# Maps a betwar IdSport board to the `Sport` string on the saveLine payload.
#
# ⚠️ The Sport value MUST be a key of core-api's betWarSportTypes
# (services/core-api/src/controllers/Line/LineConsts.js). A value outside
# that map is dropped with "BetWar: Skipping unsupported sport/rotation" and
# the game silently never gets odds. Valid keys today:
#
#   NBA, 1H-NBA, NCAA, NCAAB, NCAAF, WNBA, NFL, MLB, F5-MLB,
#   UFC/UFCMMA/MMA, ATP, WTA, GOLF, NHL
#
# NOT in that map: NFL-PRESEASON, 1H-NFL, 1H-NCAAF, NCAAF-EXTRAS. Football
# halves therefore cannot be published until core-api learns those keys.
#
# ⚠️ STRAIGHT-BET GAME BOARDS ONLY. Do NOT copy board lists from SPORT_IDS
# above without checking what each board is. The two maps have opposite
# safety properties:
#
#   SPORT_IDS (betting)  — looks up ONE gn the seeder already chose, so an
#                          extra board in the pool is inert.
#   ODDS_BOARDS (odds)   — publishes EVERYTHING it sees, so a futures or
#                          LIVE board becomes bogus straight-bet lines on a
#                          real game's rotation.
#
# That is not hypothetical: SPORT_IDS["MLB"] resolves to boards 1, 2, 13, 8,
# 15, 12, 11 — and probing them live on 2026-08-17 showed only 1 and 2 are
# game boards. 13 is "MLB - Team Futures", 8 "MLB - Season Long Player
# Futures", 12 and 11 "MLB - Futures", 15 "MLB - LIVE" (6-digit rotations).
#
# Every board below was verified with /api/debug-schedules on 2026-08-17; the
# comment records the league label the book returned. Re-probe before adding
# one. odds_publisher warns at runtime if a board ever starts returning a
# futures/live/props label.
#
# An out-of-season board returns an empty block and costs nothing, so they
# stay listed year-round on purpose — pruning boards "for the season we're in"
# is what silently dropped a year of preseason lines in fourcasterapi#825.
ODDS_BOARDS = {
    # ── Football ──  (labels verified 2026-08-17)
    70: "NFL",       # "NFL" — generic regular-season board
    72: "NFL",       # "NFL - Preseason". Published as NFL because core-api has
                     # no NFL-PRESEASON key; the games still match on
                     # rotation, so this beats dropping them entirely.
    74: "NFL",       # "NFL - Week 1"
    408: "NFL",      # "NFL - Playoffs"
    98: "NCAAF",     # "College Football"
    99: "NCAAF",     # "College Football - Extra"
    378: "NCAAF",    # "College Football - FCS"
    397: "NCAAF",    # "College Football - Bowls"
    398: "NCAAF",    # "College Football - Playoffs"
    490: "NCAAF",    # "College Football - Early Extra"
    # ── Basketball ──
    25: "NBA",       # "NBA"
    526: "NBA",      # "NBA - Finals" — Finals GAMES, not a futures board
    51: "WNBA",      # "WNBA"
    # ── Baseball ──
    # Main game boards only. Boards 8/11/12/13 are futures and 15 is
    # "MLB - LIVE"; all five are deliberately excluded.
    1: "MLB",        # "MLB" — the main board on this book
    2: "MLB",        # "MLB" — secondary game board (3 is the All-Star board)
    # ── Combat ──
    170: "UFCMMA",   # "UFC Fight Night"
    171: "UFCMMA",   # "UFC - 330" (numbered events)
    # ── Tennis ──
    # DGS rotates tennis between two sub-type boards and only one carries
    # games at a time, so both must be polled.
    177: "ATP",      # "Tennis - Mens"
    178: "ATP",      # "Tennis - Mens"
    179: "WTA",      # "Tennis - Womens"
    181: "WTA",      # "Tennis - Womens"
    # ── Golf ──  (boards verified 2026-08-25)
    # Per-EVENT boards only. The generic 561 "Mens Golf" / 562 "Womens Golf"
    # boards carry a $1 account limit (lmt m/s/t/tt = 1) and never hold
    # games, so they are deliberately excluded — same pattern as NFL's empty
    # generic board 70 vs the real 72/74. Board 592 is a second "Tour
    # Championship" board (m=500 vs 573's m=2000); its role is unidentified,
    # so it stays out until a live event distinguishes the two.
    573: "GOLF",     # "Tour Championship" — lmt m=2000 s=500 t=500
}

# ── Parked: verified game boards, not currently polled ───────
#
# Each Sport costs one schedules call per cycle (~0.21s) whether or not it has
# games, so out-of-season sports are parked here rather than deleted. Deleting
# them is what loses the verified board ids and their labels; parking keeps
# both, so turning a sport back on is moving lines between two dicts.
#
# ⚠️ NOTHING MOVES BACK ON ITS OWN. A parked sport publishes no BETWAR odds at
# all, which looks identical to a broken scraper. fourcasterapi#825 is the
# precedent: football boards were pruned "for the season we're in" and every
# preseason line silently vanished for a year.
#
#   NHL    — parked 2026-08-17. Regular season opens early October.
#   NCAAB  — parked 2026-08-17. Season opens early November.
#
# To re-enable, move the entries back into ODDS_BOARDS. No other change is
# needed; board_groups() picks them up automatically.
ODDS_BOARDS_PARKED = {
    339: "NHL",      # "NHL"
    527: "NHL",      # "NHL - Stanley Cup" — Cup GAMES
    41: "NCAAB",     # "NCAA Basketball"
    39: "NCAAB",     # "March Madness"
    368: "NCAAB",    # "Conference Tournaments"
    372: "NCAAB",    # "NIT Tournament"
}

# Derivative boards: (IdSport, Period) → Sport. core-api prefixes a "1" onto
# the rotation for these leagues before matching, so we publish the raw board
# rotation exactly as we do for full-game boards.
#
# F5-MLB only for now. 1H-NBA is intentionally NOT published yet — halves can
# be added here once the full-game path has run clean for a while.
ODDS_PERIOD_BOARDS = {
    (1, 1): "F5-MLB",
}

# Environment override, same shape as SPORT_IDS_BW:
#   ODDS_BOARDS_BW='{"232": "WORLD-CUP"}'
try:
    _odds_boards_override = os.environ.get("ODDS_BOARDS_BW")
    if _odds_boards_override:
        ODDS_BOARDS.update(
            {int(k): v for k, v in json.loads(_odds_boards_override).items()}
        )
        print(f"📋 Odds boards overridden: {ODDS_BOARDS}")
except Exception as e:
    print(f"⚠️ Ignoring malformed ODDS_BOARDS_BW: {e}")

# ── Intervals ────────────────────────────────────────────────
# Sleep between passes. A pass is one schedules call per Sport (boards are
# batched), ~0.2s each, so the full cycle is roughly
# (number of Sports x 0.2s) + this interval.
#
# The legacy BetwarLineManager ran at 4s explicitly "to reduce CF pressure and
# proxy bandwidth". We run at 1s: this process reuses the betting server's
# already-authenticated session rather than re-fetching through a proxy, and
# only games whose prices actually moved are POSTed, so saveLine volume tracks
# line movement rather than poll cadence. If betwar.ag starts rate-limiting or
# Cloudflare-challenging, this is the first knob to turn back up.
ODDS_POLL_INTERVAL = int(os.getenv("ODDS_POLL_INTERVAL", "1"))

# Periodic full re-post of every tracked game regardless of change detection.
# core-api caches BETWAR game metadata (match_id, limits) in redis for 24h;
# this keeps a game whose price never moves from letting that entry lapse.
ODDS_FULL_REFRESH_INTERVAL = int(os.getenv("ODDS_FULL_REFRESH_INTERVAL", "600"))

# Daily full re-post timed to land JUST AFTER the monkey BETWAR seeder unlocks,
# so it wakes to a complete, freshly-written set of MarketOdds and reseeds every
# game at once instead of trickling in as prices happen to move.
#
# The seeder unlocks at 09:00 Central (BetWar.seeder.js scheduleLockJobs). This
# defaults to 09:01 rather than 09:00 on purpose: at exactly 09:00 the unlock
# POST and this push race, and odds that land a moment before the account is
# unlocked are wasted. A minute of slack costs nothing and removes the race.
#
# This is separate from the wake-from-idle republish. The publisher clears its
# price-signature cache whenever it idles, so its first pass after the driver
# comes up already re-posts everything — but that is tied to the BETTING
# server's active-hours schedule, not the seeder's lock schedule, and the two
# are independent. This is the one that is pinned to the seeder.
#
# Format "HH:MM" Central. Set empty to disable.
ODDS_UNLOCK_REFRESH_CT = os.getenv("ODDS_UNLOCK_REFRESH_CT", "09:01")


def _parse_hhmm(raw):
    """Parse "HH:MM" into (hour, minute); None if unset or malformed."""
    if not raw:
        return None
    try:
        hh, mm = str(raw).strip().split(":")
        hh, mm = int(hh), int(mm)
    except (TypeError, ValueError):
        print(f"⚠️ Ignoring malformed ODDS_UNLOCK_REFRESH_CT: {raw!r}")
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        print(f"⚠️ Ignoring out-of-range ODDS_UNLOCK_REFRESH_CT: {raw!r}")
        return None
    return hh, mm


ODDS_UNLOCK_REFRESH_AT = _parse_hhmm(ODDS_UNLOCK_REFRESH_CT)
