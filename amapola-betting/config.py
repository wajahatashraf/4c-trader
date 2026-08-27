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
    # ── Football ──
    # NFL, NCAAF and their 1H derivatives. APEX multiplexes every football
    # league onto one Sport=Football bucket that LineController splits by
    # rotation + game date, and the layoff arrives with sport_name = the
    # 4casters league code. Every code the seeder can emit must exist as a key
    # here: a missing one falls through to `configs_to_fetch = SPORT_CONFIGS`
    # (the full 11-call sweep), finds no football row, fails NO MATCH, and the
    # seeder responds by cancelling amapola's book on that game — so the first
    # fill rides unhedged. Partial coverage just moves the gap to the next
    # season boundary.
    #
    # Labels probed live on this account 2026-08-27 through the prod bot's
    # /api/debug-betting-call, with board membership proved by the gameNum
    # filter rather than by row counts:
    #
    #   sportType="Football", sportSubType="NFL"              → NFL board
    #       (GameNum 115139072, New England @ Seattle, rot 451)
    #   sportType="Football", sportSubType="College Football"  → NCAAF board
    #       (GameNum 115155977, North Carolina @ TCU)
    #   sportType="Football", sportSubType=""                  → BOTH boards
    #       (each GameNum above resolves under "" and only under its own label)
    #   "NCAA Football" / "NFL Preseason" / "Pro Football" /
    #   "Football" / "College Football - Extra"                → 0 rows
    #
    # So unlike bone — which has no working pro-football label and must use the
    # superset for everything — amapola exposes real "NFL" and "College
    # Football" sub-types and we *could* pin them for narrower pools. We
    # deliberately don't. The failure modes are wildly asymmetric: a sub-type
    # that stops matching (a relabel, or a game filed under a board we haven't
    # seen, e.g. the "- Extra"/preseason variants that are empty today and so
    # cannot be confirmed) costs an unhedged fill, while the superset's only
    # cost is that NFL and NCAAF rows share one candidate pool. That pool is
    # ambiguous solely for find_game_by_rotation, the fallback used when the
    # payload carries no amapola GameNum — and APEX always sends one as
    # userReference.mid, so the match resolves O(1) by GameNum and the rotation
    # path is never reached. Pin later if we ever want the narrower pool; the
    # SPORT_CONFIGS_BA env override on the VM does it without a rebuild.
    #
    # ⚠️ PeriodNumber=1 football rows are UNOBSERVED: period=0 returns rows,
    # period=1 and period=2 were both empty on 2026-08-27, so the three 1H-*
    # keys are structurally right but untested against a real half. They will
    # simply find no row until amapola posts one. Same open question as bone.
    #
    # These add no extra API calls — fetch_live_games de-dupes on
    # (sportType, sportSubType), so all seven keys resolve to one offering call.
    "NFL-PRESEASON":    {"sportType": "Football", "sportSubType": "", "period": 0},
    "NFL":              {"sportType": "Football", "sportSubType": "", "period": 0},
    "NCAAF":            {"sportType": "Football", "sportSubType": "", "period": 0},
    "NCAAF-EXTRAS":     {"sportType": "Football", "sportSubType": "", "period": 0},
    "1H-NFL-PRESEASON": {"sportType": "Football", "sportSubType": "", "period": 1},
    "1H-NFL":           {"sportType": "Football", "sportSubType": "", "period": 1},
    "1H-NCAAF":         {"sportType": "Football", "sportSubType": "", "period": 1},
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

# ── Bet limits ──
# betamapola rejects wagers under $10 ("Below Minimum wager amount … the
# limit is: 10"), so sub-minimum requests are skipped up front instead of
# burning a full place attempt the book will refuse.
MIN_BET_AMOUNT = float(os.getenv("AMAPOLA_MIN_BET_AMOUNT", "10"))

# How long a bet waits for the wager lock (session.wager_lock) before giving up.
# Bounds the pile-up when one bet is stuck in a relogin or a max-wager cascade:
# past this, a late fill would be re-priced by the book anyway, so failing with
# a clear reason beats queueing behind an unbounded stall.
WAGER_LOCK_TIMEOUT_S = float(os.getenv("AMAPOLA_WAGER_LOCK_TIMEOUT_S", "30"))

# ── Background monitor settings ──
# Tighter interval = faster detection of an externally-kicked session (the
# write-gated probe runs each cycle), which shrinks the window in which a bet is
# the first to discover a dead session and eats the reactive relogin. Env-tunable.
HEALTH_CHECK_INTERVAL = int(os.getenv("HEALTH_CHECK_INTERVAL_S", "15"))   # seconds (was 30)
RAM_CHECK_INTERVAL = 1200    # 20 minutes
RAM_CRITICAL = 85            # restart at this %

# ── Write-gated session probe (Phase 1b, ported from bone) ──
# In addition to the read-side GetSportOffering probe, the health check fires
# a session-gated call so it can detect betamapola killing our JWT on the write
# side ("Another user has taken over your session" / write-side SessionExpired)
# — which never shows on the read endpoint, so today a bet is the first thing
# to discover it and pays the relogin on its critical path.
#
# ⚠️ NEITHER CANDIDATE ACTUALLY GATES ON THE KICK. Read the whole note before
# changing the URL in the belief that a different endpoint will catch it:
#
#   Betting.asmx/GetOpenPlays    — probed OK one second before AddToWager
#                                  returned SessionExpired=true (2026-07-10,
#                                  ticket 135926932).
#   reports.asmx/GetPendingWagers (current default) — over the 3 weeks to
#                                  2026-08-27: 0 takeover detections across
#                                  2,000+ "probe OK" cycles, while 32 bets
#                                  were kicked at AddToWager in the same
#                                  window. Same blindness, now measured.
#
# Those are the only two Betting/reports methods on this book that answer with
# a parseable envelope at all — every other name tried (GetBalance,
# GetWagerSlip, GetCurrentWagers, GetAccountInfo, ClearWager, RemoveFromWager,
# GetSportLimits, GetWagerHistory, GetCustomerProfile) returns SERVER_500, and
# AddToWager against a non-existent gameNumber also 500s, so it cannot be used
# as a harmless canary either (all probed live 2026-08-27).
#
# The token-rotation hypothesis is dead too: 0 of 1,500 probes ever saw a token
# newer than the one we pin, so the book is not silently rotating it.
#
# AddToWager against a REAL game is the only call observed to surface the kick,
# which is why the genuine canary below is a real AddToWager and is opt-in.
# Keep this probe for what it does do — catching hard failures (AUTH_EXPIRED,
# transport errors) — and do not mistake "probe OK" for a live write session.
#
# The probe ONLY triggers relogin when the response parses and matches a
# takeover phrase / Code 5 / SessionExpired. Other failures (HTTP errors,
# malformed bodies) are logged but ignored so a misconfigured probe URL can
# never cause a relogin storm.
BETTING_PROBE_ENABLED = os.environ.get("BETTING_PROBE_ENABLED", "true").lower() not in ("0", "false", "no")
BETTING_PROBE_URL = os.environ.get(
    "BETTING_PROBE_URL",
    "https://betamapola.com/sports/Api/reports.asmx/GetPendingWagers",
)
_BETTING_PROBE_PAYLOAD_DEFAULT = {"customerId": USERNAME, "rollingIfBetMode": False}
try:
    _probe_payload_env = os.environ.get("BETTING_PROBE_PAYLOAD")
    BETTING_PROBE_PAYLOAD = (
        json.loads(_probe_payload_env) if _probe_payload_env
        else _BETTING_PROBE_PAYLOAD_DEFAULT
    )
except Exception:
    BETTING_PROBE_PAYLOAD = _BETTING_PROBE_PAYLOAD_DEFAULT

# Probe cadence: randomized interval between write-gated probes so the
# traffic isn't machine-regular (2026-07-10). Env-tunable.
BETTING_PROBE_MIN_INTERVAL_S = float(os.getenv("BETTING_PROBE_MIN_INTERVAL_S", "45"))
BETTING_PROBE_MAX_INTERVAL_S = float(os.getenv("BETTING_PROBE_MAX_INTERVAL_S", "90"))

# ── Write-side canary (AddToWager, OPT-IN — default OFF) ──
# The only call proven to surface a DGS supersession kick is AddToWager on a
# real game (see the note above). Running it on a cadence would move the ~5s
# reactive relogin off the bet's critical path — 48% of fills in the 3 weeks to
# 2026-08-27 paid it, median 8.15s vs 1.28s for a clean fill.
#
# It is OFF by default because it is a WRITE: AddToWager registers the line in
# the session's server-side wager slip. It places nothing (ProcessTicket is what
# places, and it submits an explicit wagersData list), but dangling slip state is
# already a known source of "Wager already processed" Code 1 errors on this book,
# so a periodic write is not something to enable untested underneath live money.
#
# To validate before trusting it: set AMAPOLA_WRITE_CANARY=true, then confirm in
# the logs that (a) `write_canary` report_log events show session_expired=true
# strictly BEFORE the next bet's AddToWager would have been kicked, and (b) no
# new "Wager already processed" failures appear. Turn it off again if either
# check fails.
WRITE_CANARY_ENABLED = os.environ.get("AMAPOLA_WRITE_CANARY", "false").lower() in ("1", "true", "yes")
# Which board the canary pulls its probe game from. Must be a SPORT_CONFIGS key
# that is actually carrying games, or the canary no-ops for that cycle.
WRITE_CANARY_SPORT = os.environ.get("AMAPOLA_WRITE_CANARY_SPORT", "NFL")
WRITE_CANARY_MIN_INTERVAL_S = float(os.getenv("AMAPOLA_WRITE_CANARY_MIN_INTERVAL_S", "45"))
WRITE_CANARY_MAX_INTERVAL_S = float(os.getenv("AMAPOLA_WRITE_CANARY_MAX_INTERVAL_S", "90"))
# The canary writes to the wager slip, so it takes session.wager_lock like a
# real bet does. It is only a probe: if a bet already holds the lock, skip this
# cycle rather than queue behind it — that bet will surface any kick itself.
WRITE_CANARY_LOCK_WAIT_S = float(os.getenv("AMAPOLA_WRITE_CANARY_LOCK_WAIT_S", "5"))

# ── Post-relogin offering warm-up ──
# A freshly logged-in session has no offering state registered, so the first
# GetSportOffering after a relogin can come back Data:null — an empty board.
# Observed 2026-08-27 10:43: a proactive soft relogin finished 0.5s before a
# WNBA bet arrived, the board read 0 games, and the bot spent another relogin +
# refetch rescuing it (16.17s, the slowest fill in 3 weeks). The health check's
# own read probe only ever asks for Basketball/NBA, so every other board stays
# cold until something asks for it — and that something is usually a bet.
#
# Warming every configured (sportType, sportSubType) right after a relogin costs
# one offering call per board off the critical path and closes the window. This
# is also what makes tightening PROACTIVE_RELOGIN_S viable: more relogins would
# otherwise mean proportionally more cold-board windows.
RELOGIN_WARM_OFFERING = os.environ.get("AMAPOLA_RELOGIN_WARM_OFFERING", "true").lower() not in ("0", "false", "no")

# ── Pending-wagers tracker (reports.asmx) ──
# GetPendingWagers is the account's actual pending-bet list. Betting.asmx/
# GetOpenPlays is NOT — DGS "open plays" are open parlay/teaser slots, which
# is why it returned [] while pending wagers existed (verified live
# 2026-07-09 via /api/debug-betting-call). customerId comes from the payload,
# so this also works on books whose JWT carries a null account claim.
PENDING_WAGERS_URL = "https://betamapola.com/sports/Api/reports.asmx/GetPendingWagers"
PENDING_WAGERS_PAYLOAD = {"customerId": USERNAME, "rollingIfBetMode": False}

# ── Token-rotation diagnostic (read-only) ──
# Each health cycle, re-call the session-gated probe endpoint and inspect the
# RESPONSE (headers/body/cookie) for a JWT newer than the one we pin. Confirms
# (or rules out) the hypothesis that betamapola rotates the token during normal
# use while we keep the stale login token → early SessionExpired. Pure logging,
# no behavior change; flip off via env once we have an answer.
# ANSWERED 2026-08-27: no. 0 of 1,500 probes in 3 weeks saw a token newer than
# the pinned one (newer_than_pinned=False every time), so the book does not
# rotate it and this cannot be the cause of the early SessionExpired. Now off
# by default — it was ~1,500 extra session-gated calls buying a settled answer.
TOKEN_ROTATION_PROBE_ENABLED = os.environ.get("TOKEN_ROTATION_PROBE_ENABLED", "false").lower() not in ("0", "false", "no")