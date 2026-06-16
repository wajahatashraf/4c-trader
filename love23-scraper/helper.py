# helper.py
"""
Love23-specific helpers: schema builder, Telegram notifications.
Leagues are fetched dynamically from GET /v1/sports/leagues — no hardcoded config.
"""

import os
import requests
from typing import Dict, Optional
from datetime import datetime as _dt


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