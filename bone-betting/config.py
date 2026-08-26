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

# ── Bet limits ──
# Floor for bets worth placing, used by the max-wager retry cascade: a book
# cap below this means the line is effectively circled off (observed
# 2026-07-16: WNBA spread capped at $1.00, where the $1 probe then failed
# bone's own $1 to-win minimum — a guaranteed catch-22 at negative odds).
# Unlike amapola this is not a confirmed book-wide rejection threshold
# (that line's minimum was $1 in to-win units), just a "not worth chasing"
# floor.
MIN_BET_AMOUNT = float(os.getenv("BONE_MIN_BET_AMOUNT", "10"))

# ── Sport configs for bone.ag GetSportOffering API ──
# Real bone.ag sportType / sportSubType labels (verified live 2026-05-30).
# Halves / F5 are NOT separate sub-types — they live as additional rows on
# the parent sub-type with PeriodNumber=1 (full game = 0, 1H/F5 = 1, 2H = 2).
# So for F5-MLB / 1H-NBA we point at the parent sub-type and the bot filters
# by PeriodNumber from the seeder's payload.
#
# Apex pushes lines for: MLB, F5-MLB, MLB-SERIES, NBA, 1H-NBA, NBA-SERIES,
# WNBA, NHL, NHL-SERIES, NCAAB, CHAMPIONS-LEAGUE, WORLD-CUP. Some are not
# currently offered on bone.ag (offseason / not carried) — they'll resolve
# to an empty offering response and the bet will fail to match (as expected).
SPORT_CONFIGS = {
    # Baseball
    "MLB": {"sportType": "Baseball", "sportSubType": "MLB", "period": 0},
    "F5-MLB": {"sportType": "Baseball", "sportSubType": "MLB", "period": 1},
    "MLB-SERIES": {"sportType": "Baseball", "sportSubType": "Series", "period": 0},
    # Basketball
    "NBA": {"sportType": "Basketball", "sportSubType": "NBA", "period": 0},
    "1H-NBA": {"sportType": "Basketball", "sportSubType": "NBA", "period": 1},
    "NBA-SERIES": {"sportType": "Basketball", "sportSubType": "Series", "period": 0},
    "WNBA": {"sportType": "Basketball", "sportSubType": "WNBA", "period": 0},
    "NCAAB": {"sportType": "Basketball", "sportSubType": "College Basketball", "period": 0},
    # Hockey
    "NHL": {"sportType": "Hockey", "sportSubType": "NHL", "period": 0},
    "NHL-SERIES": {"sportType": "Hockey", "sportSubType": "Series", "period": 0},
    # Football — NFL preseason, regular-season NFL and NCAAF, plus their 1H
    # derivatives. APEX multiplexes all of them onto one Sport=Football bucket
    # that LineController splits by rotation + game date, and the layoff
    # arrives with sport_name = the 4casters league code. Every one of these
    # keys must exist: a league code that is missing here falls through to the
    # full sweep, finds no football row, fails NO MATCH, and the seeder
    # responds by cancelling bone's whole book on that game — so the first
    # fill rides unhedged. Partial coverage just moves the gap to the next
    # season boundary.
    #
    # sportSubType is EMPTY on purpose — and as of 2026-08-26 that is no
    # longer a guess. bone carried its first football board that day and both
    # halves of the pair were probed live on this account:
    #
    #   sportType="Football", sportSubType=""                 → 8 rows
    #   sportType="Football", sportSubType="College Football" → the same 8 rows
    #   sub-type "NFL" / "Pro Football" / "Football"          → 0 rows
    #
    # So "Football" is the right sportType (it was unverifiable before only
    # because bone carried no football at all), "College Football" is bone's
    # real NCAAF label — the same convention as the verified "College
    # Basketball" NCAAB entry — and there is no pro-football board to name
    # yet. An empty sub-type returns the whole sportType as a superset (also
    # verified 2026-08-14: Tennis + "" → 72 rows spanning both ATP and WTA),
    # which is exactly why it stays empty here: "" already matches the college
    # rows AND will pick up the NFL / preseason rows the moment bone posts
    # them, under whatever label they turn out to carry. Pinning "College
    # Football" would buy a narrower pool for NCAAF at the price of leaving
    # NFL and NFL-PRESEASON aimed at a string nobody has seen.
    #
    # Cost of the superset: NFL and NCAAF rows share one candidate pool, and
    # football rotation numbers do collide across those leagues. That is only
    # reachable through find_game_by_rotation, the fallback used when the
    # payload carries no bone GameNum — APEX always sends one as
    # userReference.mid, and the rotation path has not fired once in 7 days of
    # logs. A wrong sub-type label, by contrast, breaks every football bet.
    #
    # ...and the 2026-08-26 probe confirmed the rotation path stays unreached
    # for football: bone GameNum 87487668 (Hawaii/Stanford, Team1RotNum 311)
    # is exactly the `mid` APEX puts on our NCAAF market odds for that game,
    # so the match resolves O(1) by GameNum.
    #
    # ⚠️ Still unobserved: PeriodNumber=1 football rows. Every one of the 8
    # rows on that board was a full game, so the three 1H-* keys below are
    # untested against a real half — they will simply find no row until bone
    # posts one. Re-probe when a 1H football game or an NFL board appears:
    #   /api/debug-offering?sportType=Football&sportSubType=
    # Corrections can go in without a rebuild via the SPORT_CONFIGS_BONE env
    # override on the VM.
    "NFL-PRESEASON":    {"sportType": "Football", "sportSubType": "", "period": 0},
    "NFL":              {"sportType": "Football", "sportSubType": "", "period": 0},
    "NCAAF":            {"sportType": "Football", "sportSubType": "", "period": 0},
    "NCAAF-EXTRAS":     {"sportType": "Football", "sportSubType": "", "period": 0},
    # 1st-half football (period 1), same shape as 1H-NBA above: bone files
    # halves as extra rows on the parent with PeriodNumber=1, so we point at
    # the same offering and let _filter_by_period do the rest. These add no
    # extra API calls — fetch_live_games de-dupes on (sportType, sportSubType),
    # so all seven keys here resolve to a single GetSportOffering row.
    "1H-NFL-PRESEASON": {"sportType": "Football", "sportSubType": "", "period": 1},
    "1H-NFL":           {"sportType": "Football", "sportSubType": "", "period": 1},
    "1H-NCAAF":         {"sportType": "Football", "sportSubType": "", "period": 1},
    # Soccer (3-way; we don't actually emit soccer ML right now, but the
    # subtype labels are right for spreads/totals).
    "CHAMPIONS-LEAGUE": {
        "sportType": "Soccer",
        "sportSubType": "Concacaf Champions League",
        "period": 0,
    },
    # Subtype is "Fifa World Cup" (NOT "World Cup") — verified live against
    # bone.ag's GetSportOffering response: sportSubType="Fifa World Cup",
    # SportSubTypeId=79268, CorrelationID "Socc-Fifa…". Querying "World Cup"
    # returns an empty offering, so every WC soccer bet came back NO MATCH.
    "WORLD-CUP": {"sportType": "Soccer", "sportSubType": "Fifa World Cup", "period": 0},
    "INTERNATIONAL-FRIENDLIES": {
        "sportType": "Soccer",
        "sportSubType": "International Friendlies",
        "period": 0,
    },
    # MMA — bone.ag uses sportType="Mixed Martial Arts" (NOT "Fighting" — the
    # amapola label, which returned 0 games here). Verified live via the
    # GetSportOffering request payload bone.ag's own UI makes. UFC bouts are
    # moneyline-only (handicap=None). UFCMMA is the seeder's name for this
    # market — kept as an alias so payloads route correctly without an APEX
    # change.
    "UFC":    {"sportType": "Mixed Martial Arts", "sportSubType": "UFC", "period": 0},
    "UFCMMA": {"sportType": "Mixed Martial Arts", "sportSubType": "UFC", "period": 0},
    # Golf — PGA Matchups market (head-to-head player-vs-player props). Add
    # GOLF and PGA-MATCHUPS as keys so the seeder can use either naming.
    #
    # sportSubType is EMPTY on purpose: bone.ag files golf matchups under a
    # per-tournament subtype (verified live 2026-07-15: The Open head-to-heads
    # sat under "The Open Championship Tourname" — a 30-char-truncated DGS
    # label — while "PGA Matchups" returned zero rows, missing an $850 bet
    # seeded as league FED-EX-500). An empty subType returns ALL golf rows
    # (superset, verified live incl. the missed GameNum via gameNum filter),
    # and the matcher keys on GameNum anyway, so over-fetching is harmless.
    # This also makes the unknown-league full sweep golf-proof: any future
    # golf league key the seeder invents still reaches these rows.
    "GOLF":          {"sportType": "Golf", "sportSubType": "", "period": 0},
    "PGA-MATCHUPS":  {"sportType": "Golf", "sportSubType": "", "period": 0},
    "FED-EX-500":    {"sportType": "Golf", "sportSubType": "", "period": 0},
    # Tennis — singles main tour. ATP = men, WTA = women. Spread (games),
    # Moneyline, Totals (games). Sub-type labels mirror bone.ag's left-nav UI
    # (TENNIS-ATP / TENNIS-WTA). If sportType="Tennis" turns out wrong, override
    # via SPORT_CONFIGS_BONE env var on the VM (no rebuild).
    "ATP": {"sportType": "Tennis", "sportSubType": "ATP", "period": 0},
    "WTA": {"sportType": "Tennis", "sportSubType": "WTA", "period": 0},
}

SPORT_ALIASES = {
    # Series sub-types on bone.ag are currently empty rows — APEX seeds
    # "NBA-SERIES" / "NHL-SERIES" wagers against per-game offerings. Route
    # both alias keys to the regular NBA / NHL sub-types so the matcher
    # finds the GameNum without us having to change anything upstream.
    "NBA-SERIES": ["NBA"],
    "NHL-SERIES": ["NHL"],
}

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

# ── Write-gated session probe (Phase 1b) ──
# In addition to the read-side GetSportOffering probe, the health check fires
# a write-gated call so it can detect bone.ag's "Another user has taken over
# your session" kicker (Code 5) — which never shows on the read endpoint.
#
# Default target: reports.asmx/GetPendingWagers — the account's real pending-
# bet list. Previous target Betting.asmx/GetOpenWagers 500s on bone (JWT
# carries a null account claim; verified live 2026-07-09 via
# /api/debug-betting-call), so the probe had been silently useless — its
# errors are ignored by design. GetPendingWagers takes customerId in the
# payload, so the null claim doesn't matter. Caveat (from amapola, same DGS
# stack, 2026-07-10): reports endpoints answered normally one second before
# AddToWager returned SessionExpired=true, so treat this probe as best-effort,
# not proof of a live write session.
#
# The probe ONLY triggers relogin when the response parses and matches a
# takeover phrase. Other failures (HTTP errors, malformed bodies) are logged
# but ignored so a misconfigured probe URL can never cause a relogin storm.
BETTING_PROBE_ENABLED = os.environ.get("BETTING_PROBE_ENABLED", "true").lower() not in ("0", "false", "no")
BETTING_PROBE_URL = os.environ.get(
    "BETTING_PROBE_URL",
    "https://bone.ag/sports/Api/reports.asmx/GetPendingWagers",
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
# GetPendingWagers is the account's actual pending-bet list; it takes
# customerId in the payload, so it works even though bone's JWT carries a
# null account claim (which is why Betting.asmx/GetOpenWagers 500s here —
# verified live 2026-07-09 via /api/debug-betting-call).
PENDING_WAGERS_URL = "https://bone.ag/sports/Api/reports.asmx/GetPendingWagers"
PENDING_WAGERS_PAYLOAD = {"customerId": USERNAME, "rollingIfBetMode": False}
