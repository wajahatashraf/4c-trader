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
    PASSWORD = '#f#cPH3JQStigY'
    USER_ID = os.getenv("USER_ID", "5273058")
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🔴 RUNNING IN PRODUCTION MODE - REAL MONEY BETS")
else:
    LOGIN_URL = "https://be.sports411.ag/en/logout/"
    MAIN_URL = "https://be.sports411.ag/en/sports/basketball/nba/game-lines/"
    USERNAME = "95863"
    PASSWORD = '#f#cPH3JQStigY'
    USER_ID = os.getenv("USER_ID", "5273058")
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE - TEST BETS ONLY")

# ── Telegram ──
TELEGRAM_BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN",
    "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M",
)
FAILED_BET_CHAT_ID = "-5058177587"

# ── 4Casters API (read-only: upcoming games for matching) ──
# Same endpoint the polymarket-poller uses to fetch 4casters games by league.
FOURCASTERS_API_URL = os.getenv(
    "FOURCASTERS_API_URL", "https://api.4casters.io/exchange/v2/getGames"
)
FOURCASTERS_TOKEN = os.getenv(
    "FOURCASTERS_TOKEN",
    "6e72e1feb75049e8cfd746062fb088a32c57a6dfb57d60cf92e93bb05293d00944ca483d01d6d3b4dab37149cd53e705d57c45ef939588248e3aea146a6c047d96442cb578412216828ec60f0b505e7140243c80742ad53e12f5bd11066e87ad44abdba6b110421edd0d94bff7160a0e92d3c3fabc1116fe67476f45d6378060",
)

# How long (seconds) a league's 4Casters board is reused before it is refetched.
# The place-bet path resolves `fourc_game_id` against this board; a miss forces
# one immediate refetch regardless of the TTL (see fourc_games.find_fourcaster_game),
# so this only bounds how stale a HIT may be.
FOURCASTERS_GAMES_TTL = int(os.getenv("FOURCASTERS_GAMES_TTL", "45"))

# ── Account action rate ──
# This is a 90% action account: a wager is only credited with part of its face
# value as action, so a bet must be GROSSED UP to buy the action we actually
# want. Adam, 2026-08-28: "$100 of action needs $109 bet" -> 1.09.
#
# Applied to `amount` immediately before the wager is built, so callers keep
# asking for the action they want and never have to know the account's rate.
# Set ACTION_GROSS_UP=1.0 to disable, or 1.1111 if the rate is ever literally
# stake x 0.9.
ACTION_GROSS_UP = float(os.getenv("ACTION_GROSS_UP", "1.09"))

# Timezone Sports411 stamps its schedule (gmdt/gmtm) in — US Eastern.
SPORTS411_TZ = "America/New_York"

# ── Sports411 API URLs ──
SCHEDULE_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/GetSchedule"
WAGER_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/SendBets"
SETRT_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/SetRt"
GETMAXRISK_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/GetMaxRiskAsync"
USEFREEPLAYS_URL = "https://be.sports411.ag/gateway/BetslipProxy.aspx/UseFreePlays"

# ── League IDs (LeaguesIdList values) ──
# NBA game lines = "3", NBA 1st halves = "202"
# WORLD-CUP = "12641" (FIFA World Cup match lines, idsport=SOC; the other
#   World Cup regions are futures/props on idsport TNT/MU and are not game lines)
# NFL "1", NFL 1st halves "104", English club soccer "10003" — read off a
#   logged-in session's GetSchedule requests (HAR capture, 2026-08-28).
# STILL MISSING: NCAAF, and whichever other soccer leagues the betcris seeder
#   seeds (MLS, LA-LIGA). A league absent here is REFUSED by the hedge road
#   (see main.py) rather than silently fetching the wrong board — use
#   GET /api/leagues?ids=<candidate> to find its id.
SPORT_VALUES = {
    "NBA": "3",
    # The id was documented in the comment above but never listed, so 1H-NBA
    # had metadata and no board to fetch.
    "1H-NBA": "202",
    "NHL": "7",
    "MLB": "5",
    "ATP": "15961",
    "WTA": "15958",
    "WORLD-CUP": "12641",
    "NFL": "1",
    "1H-NFL": "104",
    # College football. Board 2 returned exactly the 51 games 4C had on NCAAF,
    # and 108 exactly the 8 on 1H-NCAAF, so each 4C league maps to ONE board —
    # the FCS board (13484: Fordham, Merrimack) is not part of 4C's NCAAF.
    "NCAAF": "2",
    "1H-NCAAF": "108",
    # Soccer, one board per competition. Confirmed by game count + teams against
    # the 4C board on 2026-08-28. The English board carries cup fixtures too;
    # pairing is by team name + start time, so the extras never match.
    "EPL": "10003",
    "SERIE-A": "10002",
    "LA-LIGA": "12159",
    "BUNDESLIGA": "10004",
    "LIGUE-1": "10005",
    # Discovered at runtime via /api/league-id (navigate the league's page and
    # read the LeaguesIdList out of the GetSchedule call it makes), then the 4C
    # code confirmed by game count against the 4C board.
    "MLS": "10007",
    "LIGA-MX": "16172",
    "BRAZIL-SERIE-A": "12242",
    "ENGLAND-CHAMPIONSHIP": "12220",
    "WNBA": "12139",
}

# NOT mapped, and why:
#   MLS      — 4C has 15 games, but no MLS board appeared in either capture.
#   UFC      — board 20375 exists (idspt MU), but no metadata for the sport.
#   F5-MLB   — MLB shows three boards (5, 6, 503); which is first-5-innings is
#              unconfirmed, so only the configured "5" is used.
# Each is REFUSED (422) by the hedge road rather than silently mis-fetched.
#
# ⚠️ TENNIS IDS LOOK PER-TOURNAMENT. The configured ATP/WTA ids (15961/15958)
# do not match what the 2026-08-28 capture returned for the current event
# (14922 men / 14923 women). If tennis is ever hedged here, expect the id to go
# stale between tournaments — GET /api/leagues?ids=<id> is how to re-read it.

SPORT_ALIASES = {
}

# ── Sport metadata ──
# `categoryDesc` + `IdRealSport` go into the Bet object at SendBets and are
# per-SPORT, not per-league. A league missing from here falls back to
# BASKETBALL/7 in bet_placer — wrong values on the money path — so anything
# added to SPORT_VALUES wants an entry here too.
#
# FOOTBALL=2 and SOCCER=1 verified from betslip payloads (HAR, 2026-08-28);
# BASKETBALL=7 was already here. Baseball/hockey/tennis ids are still unknown,
# which is why MLB/NHL/ATP/WTA are absent — they have been riding the
# basketball fallback.
#
# Account limits seen in the same capture: PlayerLimit $10,000, per-game
# Limit $1,000 (multiplier 2.0). Hedges are the fill's win, so $10–$120 —
# nowhere near either ceiling.
SPORT_META = {
    "NBA": {"categoryDesc": "BASKETBALL", "idspt": "NBA", "IdRealSport": 7},
    "1H-NBA": {"categoryDesc": "BASKETBALL", "idspt": "NBA", "IdRealSport": 7},
    "NFL": {"categoryDesc": "FOOTBALL", "idspt": "NFL", "IdRealSport": 2},
    "1H-NFL": {"categoryDesc": "FOOTBALL", "idspt": "NFL", "IdRealSport": 2},
    # CFB is football; the pair is per-SPORT, so this is NFL's. Inferred rather
    # than captured (no college selection was added to a betslip) — if it is
    # wrong Sports411 refuses the wager, which surfaces as a failed layoff
    # rather than a wrong bet.
    "NCAAF": {"categoryDesc": "FOOTBALL", "idspt": "CFB", "IdRealSport": 2},
    "1H-NCAAF": {"categoryDesc": "FOOTBALL", "idspt": "CFB", "IdRealSport": 2},
    "EPL": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "SERIE-A": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "LA-LIGA": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "BUNDESLIGA": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "LIGUE-1": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "MLS": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "LIGA-MX": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "BRAZIL-SERIE-A": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "ENGLAND-CHAMPIONSHIP": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
    "WNBA": {"categoryDesc": "BASKETBALL", "idspt": "WNBA", "IdRealSport": 7},
    # Was riding the basketball fallback despite being a soccer book.
    "WORLD-CUP": {"categoryDesc": "SOCCER", "idspt": "SOC", "IdRealSport": 1},
}

# ── Background monitor settings ──
HEALTH_CHECK_INTERVAL = 30   # seconds
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %