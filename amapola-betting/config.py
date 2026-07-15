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

# ── Bet limits ──
# betamapola rejects wagers under $10 ("Below Minimum wager amount … the
# limit is: 10"), so sub-minimum requests are skipped up front instead of
# burning a full place attempt the book will refuse.
MIN_BET_AMOUNT = float(os.getenv("AMAPOLA_MIN_BET_AMOUNT", "10"))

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
# Default target: reports.asmx/GetPendingWagers — the account's real pending-
# bet list. Previous target Betting.asmx/GetOpenPlays probed OK one second
# before AddToWager returned SessionExpired=true (2026-07-10, ticket
# 135926932), so it does NOT gate on DGS supersession. Caveat: the pending-
# wagers tracker answered normally in that same window too — AddToWager itself
# is the only endpoint observed to surface the kick, so treat this probe as
# best-effort, not proof of a live write session.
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
TOKEN_ROTATION_PROBE_ENABLED = os.environ.get("TOKEN_ROTATION_PROBE_ENABLED", "true").lower() not in ("0", "false", "no")