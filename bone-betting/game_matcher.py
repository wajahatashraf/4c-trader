# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games, match game to payload, retry matching
# ─────────────────────────────────────────────────────────────

import json
import time

from browser import timed_call_api
from config import OFFERING_URL, SPORT_CONFIGS, SPORT_ALIASES
from odds import normalize_team, get_team_names, extract_line_data, format_odds, odds_within_tolerance
from session import lock, create_new_driver, relogin


# ═══════════════════════════════════════════════════════════════
#  PARSE OFFERING RESPONSE
# ═══════════════════════════════════════════════════════════════

def parse_offering_response(resp_text):
    """Parse GetSportOffering response → {GameNum: game_object}."""
    live_games = {}
    data = json.loads(resp_text)
    d = data.get("d", {})
    game_lines = d.get("Data", {}).get("GameLines", [])

    if not game_lines:
        print("   ⚠️ No GameLines found in response")
        return live_games

    for game in game_lines:
        game_num = game.get("GameNum")
        if game_num is not None:
            live_games[game_num] = game

    print(f"   📋 GameLines extracted: {len(live_games)}")
    return live_games


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None):
    """Fetch fresh game data from bone.ag → {GameNum: game_data}."""
    import session

    with lock:
        if session.driver is None:
            create_new_driver()

        live_games = {}

        if sport and sport in SPORT_ALIASES:
            alias_sports = SPORT_ALIASES[sport]
            configs_to_fetch = {s: SPORT_CONFIGS[s] for s in alias_sports if s in SPORT_CONFIGS}
            print(f"🔀 Sport alias '{sport}' → fetching {list(configs_to_fetch.keys())}")
        elif sport and sport in SPORT_CONFIGS:
            configs_to_fetch = {sport: SPORT_CONFIGS[sport]}
        else:
            configs_to_fetch = SPORT_CONFIGS

        for sport_name, config in configs_to_fetch.items():
            payload = {
                "sportType": config["sportType"],
                "sportSubType": config["sportSubType"],
                "wagerType": "Straight Bet",
                "hoursAdjustment": 0,
                "gameNum": None,
                "parentGameNum": None,
                "periodNumber": None,
                "requestMode": None,
                "teaserName": "",
            }

            try:
                _, resp, duration = timed_call_api(
                    session.driver, session.current_token, OFFERING_URL, payload
                )
                print(f"📡 Fetched {sport_name} ({config['sportSubType']}) in {duration:.2f}s (Bone)")
                print(f"   Raw response length: {len(resp)} chars, first 200: {resp[:200]}")

                games = parse_offering_response(resp)
                live_games.update(games)
                print(f"   → {len(games)} games found for {sport_name}")

            except RuntimeError as e:
                err = str(e)
                if "SERVER_500" in err or "AUTH_EXPIRED" in err:
                    print(f"❌ Fetch error: {err} - will relogin (Bone)")
                    raise
                print(f"⚠️ Error fetching {sport_name}: {err}")

            except Exception as e:
                print(f"❌ Unexpected error fetching {sport_name}: {e}")

        print(f"📊 Fetched {len(live_games)} total live games (Bone)")
        return live_games


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def find_game_by_rotation(rotation, live_games):
    """
    APEX/BoneSeeder doesn't have a bone.ag GameNum — it has the fourcaster
    (XAOS) away/visitor rotation number. DGS games have Team1RotNum (visitor)
    and Team2RotNum (home), so we scan for a game whose visitor rotation
    matches `rotation`.
    """
    if rotation is None:
        return None, None
    try:
        target = int(rotation)
    except (TypeError, ValueError):
        return None, None

    for game_num, game in live_games.items():
        team1 = game.get("Team1RotNum")
        team2 = game.get("Team2RotNum")
        try:
            t1 = int(team1) if team1 is not None else None
        except (TypeError, ValueError):
            t1 = None
        try:
            t2 = int(team2) if team2 is not None else None
        except (TypeError, ValueError):
            t2 = None
        if t1 == target or t2 == target:
            return game_num, game
    return None, None


def match_game(payload, live_games):
    """Match payload to a live game. Returns (game, None) or (None, mismatches)."""
    print("🔎 Matching payload (Bone):", json.dumps(payload)[:200])

    match_id = payload.get("match_id")
    rotation = payload.get("rotation")
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    game = None
    if match_id is not None:
        game = live_games.get(match_id)
    if not game and rotation is not None:
        match_id, game = find_game_by_rotation(rotation, live_games)
        if game:
            print(f"   ↪ Matched bone GameNum {match_id} via rotation {rotation}")

    if not game:
        ident = match_id if match_id is not None else f"rotation={rotation}"
        print(f"❌ No game found with {ident}")
        print(f"   Available GameNums: {list(live_games.keys())[:10]}...")
        return None, [{
            "error": f"identifier {ident} not found in live data",
            "match_id": match_id,
            "rotation": rotation,
        }]

    team1_name, team2_name = get_team_names(game)
    bet_type = bet_to_place.get("type")
    team = normalize_team(bet_to_place.get("team"))
    expected_odds = bet_to_place.get("odds")
    expected_handicap = bet_to_place.get("handicap")

    if isinstance(expected_odds, str):
        try:
            expected_odds = int(expected_odds)
        except ValueError:
            pass

    wager_id, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

    handicap_match = True if expected_handicap is None else (
        abs(float(actual_handicap) - float(expected_handicap)) < 0.01
        if actual_handicap is not None else False
    )
    odds_exact = (
        int(actual_odds) == int(expected_odds)
        if (expected_odds is not None and actual_odds is not None)
        else (expected_odds is None)
    )
    odds_better = False
    if not odds_exact and expected_odds is not None and actual_odds is not None:
        if not is_aggregator_bet:
            odds_better = int(actual_odds) >= int(expected_odds)

    print(f"\n🎲 GameNum: {match_id}")
    print(f"Team1: {team1_name}")
    print(f"Team2: {team2_name}")
    print(f"Bet Type: {bet_type} | Team: {team} (normalized) | Aggregator: {is_aggregator_bet}")
    print(f"Expected Odds: {format_odds(expected_odds)} | Actual: {format_odds(actual_odds)}")
    print(f"Expected Handicap: {expected_handicap} | Actual: {actual_handicap}")
    print(f"Wager ID (RotNum): {wager_id}")
    print(f"Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("✅ Game matched! (Bone)")
        return game, None

    mismatches = [{
        "match_id": match_id,
        "teams": [team1_name, team2_name],
        "expected_odds": expected_odds,
        "actual_odds": actual_odds,
        "expected_handicap": expected_handicap,
        "actual_handicap": actual_handicap,
        "handicap_match": handicap_match,
        "odds_exact": odds_exact,
        "odds_better": odds_better,
    }]

    print("❌ Odds worse or handicap mismatch - will retry")
    return None, mismatches


# ═══════════════════════════════════════════════════════════════
#  MATCH WITH RETRIES
# ═══════════════════════════════════════════════════════════════

def match_game_with_retry(payload, max_retries=3):
    """Match game with retries + tolerance check. Returns (game, mismatch, attempts)."""
    last_mismatch = None
    last_game = None

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"🏀 Fetching only {sport_name} games (Bone)")

    for attempt in range(1, max_retries + 1):
        print(f"\n🔍 Match attempt {attempt}/{max_retries} (real-time fetch, Bone)")

        try:
            live_games = fetch_live_games(sport=sport_name)
            game, mismatches = match_game(payload, live_games)

            if game:
                return game, None, attempt

            last_mismatch = mismatches
            match_id = payload.get("match_id")
            rotation = payload.get("rotation")
            if match_id is not None and match_id in live_games:
                last_game = live_games[match_id]
            elif rotation is not None:
                _, last_game_by_rot = find_game_by_rotation(rotation, live_games)
                if last_game_by_rot is not None:
                    last_game = last_game_by_rot

            if mismatches and any("not found" in str(m.get("error", "")).lower() for m in mismatches):
                print("❌ Game doesn't exist - returning immediately (no retries)")
                return None, last_mismatch, attempt

            is_aggregator_bet = payload.get("is_aggregator_bet", False)
            if mismatches and last_game and not is_aggregator_bet:
                m = mismatches[0]
                if (
                    m.get("handicap_match", False)
                    and not m.get("odds_better", False)
                    and odds_within_tolerance(m.get("actual_odds"), m.get("expected_odds"), tolerance=3)
                ):
                    print("⚡ Odds within 3-cent tolerance — accepting")
                    return last_game, None, attempt

            if attempt < max_retries:
                print(f"⚠️ Odds mismatch → refetching (attempt {attempt + 1}/{max_retries})...")
                time.sleep(0.5)

        except RuntimeError as e:
            err = str(e)
            if "AUTH_EXPIRED" in err or "SERVER_500" in err:
                print(f"⚠️ Auth/Server error: {err} → relogin")
                relogin()
                time.sleep(2)
            else:
                print(f"❌ Fetch error: {err}")
                last_mismatch = [{"error": str(e)}]
                if attempt < max_retries:
                    relogin()
                    time.sleep(2)

    if last_game:
        print("⛔ Odds still worse after all retries - bet will NOT be placed")
    else:
        print("⛔ Match failed after retries - game not found")

    return None, last_mismatch, max_retries