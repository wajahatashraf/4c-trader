# helper.py
"""
Love23-specific helpers: schema builder, Telegram notifications.
Leagues are fetched dynamically from GET /v1/sports/leagues — no hardcoded config.
"""

import os
import re
import requests
from typing import Dict, Optional
from datetime import datetime as _dt, timezone as _tz


# ── TELEGRAM ──────────────────────────────────────────────

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M")
MODE = os.getenv("BET_MODE", "DEV").upper()

if MODE == "PROD":
    TELEGRAM_CHAT_ID = "-4855794043"
    print("🔴 RUNNING IN PRODUCTION MODE")
else:
    TELEGRAM_CHAT_ID = "-5256864361"
    print("🟡 RUNNING IN DEVELOPMENT MODE")


def send_telegram_message(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=5
        )
        return resp.status_code == 200
    except:
        return False


# ── SCHEMA BUILDER ────────────────────────────────────────

def _safe_val(val):
    """Return '' for zero/None/empty, otherwise the value."""
    if val is None or val == "" or val == 0:
        return ""
    return val


def _kickoff_to_date(ts) -> str:
    """Convert unix timestamp to readable date string."""
    if not ts:
        return ""
    try:
        return _dt.utcfromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except:
        return str(ts)


def build_game_schema(game: dict, sport_name: str, league_name: str = "") -> Optional[dict]:
    """
    Convert a single Love23 game object into the normalized schema
    expected by api_sender / state_manager.
    """
    try:
        match_id = str(game.get("id", ""))
        if not match_id:
            return None

        is_circled = bool(game.get("cc", 0))

        return {
            "gameDate": _kickoff_to_date(game.get("kickoff")),
            "Sport": sport_name,
            "Match id": match_id,

            "Rotation": _safe_val(game.get("rot", "")),
            "HRotation": _safe_val(game.get("rot", 0) + 1) if game.get("rot") else "",

            "VTeamName": game.get("vtm", "") or "",
            "HTeamName": game.get("htm", "") or "",

            "VSpread": _safe_val(game.get("ap")),
            "VSpreadOdds": _safe_val(game.get("apm")),

            "HSpread": _safe_val(game.get("hp")),
            "HSpreadOdds": _safe_val(game.get("hpm")),

            "VMoneyline": _safe_val(game.get("am")),

            "HMoneyline": _safe_val(game.get("hm")),

            "Total": _safe_val(game.get("ou")),
            "OverOdds": _safe_val(game.get("om")),

            "UnderOdds": _safe_val(game.get("um")),

            "DrawMoney": _safe_val(game.get("dm")),

            "VSpreadLimit": "",
            "HSpreadLimit": "",
            "VMoneyLineLimit": "",
            "HMoneyLineLimit": "",
            "VTotalLimit": "",
            "HTotalLimit": "",
            "DrawMoneyLimit": "",

            "_league": league_name,
            "_lt": game.get("lt", ""),
            "_link": game.get("link", ""),
        }

    except Exception as e:
        print(f"⚠️  Schema build error for {sport_name}: {e}")
        return None


def process_schedule_response(schedule_data, sport_name: str) -> Dict[str, dict]:
    """
    Process the Love23 schedule endpoint response into {match_id: game_schema}.

    Response format: [{id, name, groups: [{name, games: [{...}]}]}]
    """
    games = {}

    if isinstance(schedule_data, str):
        try:
            schedule_data = __import__("json").loads(schedule_data)
        except:
            return games

    if not isinstance(schedule_data, list):
        schedule_data = [schedule_data] if isinstance(schedule_data, dict) else []

    for league_obj in schedule_data:
        league_name = league_obj.get("name", sport_name)

        for group in league_obj.get("groups", []):
            for game in group.get("games", []):
                raw_id = str(game.get("id", ""))
                if not raw_id:
                    continue

                is_futures = (game.get("link", 0) == 0 or game.get("htm") is None)

                if is_futures:
                    match_key = f"{raw_id}_{game.get('rot', '')}"
                else:
                    match_key = raw_id

                schema = build_game_schema(game, sport_name, league_name)
                if schema:
                    schema["Match id"] = match_key
                    games[match_key] = schema

    return games


# ── BET TYPE CONSTANTS ────────────────────────────────────
# 0 = VSpread, 1 = HSpread, 2 = Over (VTotal), 3 = Under (HTotal),
# 4 = VMoneyline, 5 = HMoneyline, 6 = DrawMoney (soccer 3-way / 1x2)
#
# DRAW_PLAY_CODE: the DGS wager "play" code for the 1x2 draw selection.
# Verified that codes 4/5 (away/home ML) work; the draw extends that
# legacy ML space with 6. NOTE: the DGS compile endpoint accepts any code
# without erroring, so 6 could not be confirmed via compile — confirm with
# a live /v1/wagers/0/send before relying on it in PROD. Keep this in sync
# with the bot's get_bet_type_code (love23-betting/bet_placer.py).
DRAW_PLAY_CODE = 6

BET_TYPE_TO_LIMIT_FIELD = {
    0: "VSpreadLimit",
    1: "HSpreadLimit",
    2: "VTotalLimit",     # Over
    3: "HTotalLimit",     # Under
    4: "VMoneyLineLimit",
    5: "HMoneyLineLimit",
    DRAW_PLAY_CODE: "DrawMoneyLimit",  # soccer 1x2 draw
}


def build_compile_bets(raw_games: list) -> list:
    """
    Build the Bets array for /v1/wagers/0/compile from raw Love23 game objects.

    Each game can produce up to 6 bet entries (spread/total/moneyline × home/away).
    Returns list of bet dicts ready for the compile payload.
    """
    bets = []

    for game in raw_games:
        gid = game.get("id")
        if not gid:
            continue

        # Map: (bet_type, base_field, price_field)
        bet_defs = [
            (0, "ap", "apm"),    # VSpread
            (1, "hp", "hpm"),    # HSpread
            (2, "ou", "om"),     # Over (VTotal)   — base = total, price = over odds
            (3, "ou", "um"),     # Under (HTotal)  — base = total, price = under odds
            (4, None, "am"),     # VMoneyline      — base = 0
            (5, None, "hm"),     # HMoneyline      — base = 0
            (DRAW_PLAY_CODE, None, "dm"),  # DrawMoney (soccer 1x2) — base = 0
        ]

        for bet_type, base_field, price_field in bet_defs:
            price = game.get(price_field)
            if price is None or price == 0 or price == "":
                continue  # No line available, skip

            base = game.get(base_field, 0) if base_field else 0
            if base is None:
                base = 0

            bet_id = f"{gid}_{bet_type}_{base}_{price}"
            bets.append({
                "Id": bet_id,
                "InitialPrice": price,
                "InitialBase": base,
                "BidPrice": price,
                "BidBase": base,
            })

    return bets


def map_compile_limits(compile_response: dict, games_schema: dict):
    """
    Take the compile response and map limits back into the games_schema dict.

    compile_response: response from /v1/wagers/0/compile
    games_schema: {match_id: game_schema_dict} — modified in place

    The compile bet IDs look like: "{gameId}_{betType}_{base}_{price}_{extra}"
    We parse out gameId and betType to find which limit field to set.
    """
    if not compile_response or "bets" not in compile_response:
        return

    # Build a lookup: game_id → {bet_type: limit}
    limits_by_game = {}

    for bet in compile_response.get("bets", []):
        bet_id = bet.get("id", "")
        limit = bet.get("limit")
        if limit is None:
            continue

        parts = bet_id.split("_")
        if len(parts) < 3:
            continue

        game_id = parts[0]
        try:
            bet_type = int(parts[1])
        except (ValueError, IndexError):
            continue

        if game_id not in limits_by_game:
            limits_by_game[game_id] = {}
        limits_by_game[game_id][bet_type] = limit

    # Now map into the schema
    for match_id, schema in games_schema.items():
        # match_id might be raw game id or "{id}_{rot}" for futures
        # Try the raw id first (strip the _rot suffix if present)
        raw_id = match_id.split("_")[0] if "_" in match_id else match_id

        game_limits = limits_by_game.get(raw_id, {})
        if not game_limits:
            continue

        for bet_type, field_name in BET_TYPE_TO_LIMIT_FIELD.items():
            if bet_type in game_limits:
                schema[field_name] = game_limits[bet_type]

# ── NCAAF (college football) ──────────────────────────────
# Wired 2026-08-28. NCAAF is enabled on the atl123 account with a 4-hours-to-
# post window and per-market limits of $10k moneyline/spread, $5k total.
#
# Verified on atl123 (2026-08-28, /v1/sports/leagues): the FOOTBALL row holds
# ONE league — idLeague 2, leagueDescription "NCAA", shortDescription
# "NCAA FOOTBALL", idSport "CFB" — carrying 40 games, listed and priced ~23h
# before kickoff. Love23's id space is NOT Paradise/betwar's (98/99 are NCAAB
# halves here). The leagues list is per-player, so if the book later turns on
# more football boards for this account (extra, bowls, playoffs) they show up
# as new rows: ncaaf_leagues_from picks those up by label and main.py ADDS
# them next to the verified id — it never removes it.
#
# Keep NCAAF_SPORT / NCAAF_LEAGUE_ID / ncaaf_leagues_from in sync with
# love23-betting/config.py.

NCAAF_SPORT = "NCAAF"   # core-api league code; what betwar publishes for college football
NCAAF_LEAGUE_ID = 2     # verified 2026-08-28 on atl123 ("NCAA" / "NCAA FOOTBALL", idSport CFB)

# Published per-market limits, by Sport. The value sent to 4casters is the
# book's compile limit capped at this number, or this number when compile
# reports nothing for the market. Games the book has zeroed stay at 0.
SPORT_LIMITS = {
    NCAAF_SPORT: {"moneyline": 10000, "spread": 10000, "total": 5000},
}

# Hours-to-post window, by Sport. A game further from kickoff than this is
# held back from 4casters entirely (never published, never compiled) and
# shows up as a NEW game the first poll after it crosses the line — which is
# what seeds it with the limits above. Sports not listed publish whenever the
# book lists them.
SPORT_POST_WINDOW_HOURS = {
    NCAAF_SPORT: 4,
}

_LIMIT_FIELD_MARKET = {
    "VSpreadLimit": "spread", "HSpreadLimit": "spread",
    "VMoneyLineLimit": "moneyline", "HMoneyLineLimit": "moneyline",
    "VTotalLimit": "total", "HTotalLimit": "total",
}

# Sub-markets that share the FOOTBALL row but are not the full-game board.
# PLAYOFFS / BOWLS / FCS / EXTRA are game boards and must stay in.
_NCAAF_EXCLUDE = re.compile(
    r"\b(1H|2H|1ST|2ND|3RD|4TH|HALF|HALVES|QUARTERS?|Q[1-4]|PROPS?|FUTURES?|LIVE|"
    r"TEAM TOTALS?|ALT|ALTERNATE|ALTERNATES|SPECIALS?|WIN TOTALS?|SEASON|"
    r"PARLAYS?|TEASERS?|AWARDS?|HEISMAN|PLAYERS?|IN[- ]PLAY)\b"
)


def ncaaf_leagues_from(leagues) -> Dict[int, str]:
    """
    Pick the college-football GAME boards out of a /v1/sports/leagues list.

    Returns {idLeague: label}. A league qualifies when its row is a football
    row, any of row / leagueDescription / shortDescription / idSport says
    COLLEGE / NCAA / CFB (the live row is desc "NCAA", short "NCAA FOOTBALL",
    idSport "CFB"), and the descriptions do not name a derivative market
    (halves, quarters, props, futures, live, team totals, ...). Empty when
    nothing matches.
    """
    found = {}
    for lg in leagues or []:
        if not isinstance(lg, dict):
            continue
        row = (lg.get("rowDescription") or "").upper().strip()
        desc = (lg.get("leagueDescription") or "").upper().strip()
        short = (lg.get("shortDescription") or "").upper().strip()
        id_sport = (lg.get("idSport") or "").upper().strip()
        lid = lg.get("idLeague")
        if not lid or "FOOTBALL" not in row:
            continue
        haystack = f"{row} {desc} {short} {id_sport}"
        if not any(k in haystack for k in ("COLLEGE", "NCAA", "CFB")):
            continue
        if _NCAAF_EXCLUDE.search(f"{desc} {short}"):
            continue
        try:
            found[int(lid)] = lg.get("leagueDescription") or lg.get("shortDescription") or desc
        except (TypeError, ValueError):
            continue
    return found


def football_row_labels(leagues) -> list:
    """Every football-row league as 'id: description' — for the log line that
    explains an empty discovery, so the fix is a pin and not a guess."""
    out = []
    for lg in leagues or []:
        if not isinstance(lg, dict):
            continue
        if "FOOTBALL" in (lg.get("rowDescription") or "").upper():
            out.append(f"{lg.get('idLeague')}: {lg.get('leagueDescription')} / {lg.get('shortDescription')}")
    return out


def hours_to_kickoff(game_date_str) -> Optional[float]:
    """Hours from now (UTC) until the schema's gameDate ("YYYY-MM-DD HH:MM",
    UTC — see _kickoff_to_date). Negative once the game has started. None
    when the date is missing or unparseable."""
    if not game_date_str:
        return None
    try:
        kickoff = _dt.strptime(game_date_str, "%Y-%m-%d %H:%M").replace(tzinfo=_tz.utc)
    except (ValueError, TypeError):
        return None
    return (kickoff - _dt.now(_tz.utc)).total_seconds() / 3600.0


def within_post_window(schema: dict) -> bool:
    """
    False when the game's Sport has an hours-to-post window and kickoff is
    still further out than that. A game with no usable date is published (the
    window can't be applied, and hiding it would be a silent drop).
    """
    window = SPORT_POST_WINDOW_HOURS.get(schema.get("Sport"))
    if window is None:
        return True
    hours = hours_to_kickoff(schema.get("gameDate"))
    if hours is None:
        return True
    return hours <= window


def apply_sport_limits(schema: dict) -> dict:
    """
    Enforce SPORT_LIMITS on one game schema, in place.

    For each market limit field: a numeric compile value is capped at the
    policy (0 stays 0 — that is the book saying no), and an empty one becomes
    the policy. Sports without a policy are untouched, as is the draw limit.
    """
    policy = SPORT_LIMITS.get(schema.get("Sport"))
    if not policy:
        return schema
    for field, market in _LIMIT_FIELD_MARKET.items():
        cap = policy.get(market)
        if cap is None:
            continue
        current = schema.get(field)
        if current in ("", None):
            schema[field] = cap
            continue
        try:
            schema[field] = min(float(current), float(cap))
        except (TypeError, ValueError):
            schema[field] = cap
        if float(schema[field]).is_integer():
            schema[field] = int(schema[field])
    return schema
