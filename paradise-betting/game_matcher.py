# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games, match game to payload, retry matching
# ─────────────────────────────────────────────────────────────

import json
import time

from browser import timed_call_api
from config import SCHEDULES_URL, SPORT_IDS, SPORT_ALIASES
from odds import (
    normalize_team,
    get_team_names,
    extract_line_data,
    get_all_lines,
    format_odds,
    odds_within_tolerance,
)
from session import driver, lock, create_new_driver, relogin


# ═══════════════════════════════════════════════════════════════
#  PARSE SCHEDULES RESPONSE
# ═══════════════════════════════════════════════════════════════

def parse_schedules_response(resp_text):
    """Parse schedules API response → {game_id: game_object}."""
    live_games = {}
    data = json.loads(resp_text)

    if not isinstance(data, list) or len(data) == 0:
        print(f"⚠️ Unexpected response type: {type(data)}, content: {str(data)[:200]}")
        return live_games

    for sport_block in data:
        sc = sport_block.get("sc", {})
        league = sc.get("l", "unknown")
        schl_list = sc.get("schl", [])

        if not schl_list:
            print(f"   ⚠️ No schedules in block (league: {league})")
            print(f"   Keys in sc: {list(sc.keys())[:10]}")
            continue

        for schedule in schl_list:
            for game in schedule.get("g", []):
                game_id = game.get("gn")
                if game_id is not None:
                    live_games[game_id] = game

        print(f"   📋 League: {league}, schedules: {len(schl_list)}, games extracted: {len(live_games)}")

    return live_games


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None):
    """Fetch fresh game data → {game_id: game_data}."""
    import session  # import module to read current driver/token

    with lock:
        if session.driver is None:
            create_new_driver()

        live_games = {}

        # Resolve which sports to fetch
        if sport and sport in SPORT_ALIASES:
            alias_sports = SPORT_ALIASES[sport]
            sports_to_fetch = {s: SPORT_IDS[s] for s in alias_sports if s in SPORT_IDS}
            print(f"🔀 Sport alias '{sport}' → fetching {list(sports_to_fetch.keys())}")
        elif sport and sport in SPORT_IDS:
            sports_to_fetch = {sport: SPORT_IDS[sport]}
        else:
            sports_to_fetch = SPORT_IDS

        for sport_name, sport_id in sports_to_fetch.items():
            if isinstance(sport_id, dict):
                # Custom payload with IdSport + Period (e.g. F5 MLB)
                payload = [{"IdSport": sport_id["IdSport"], "Period": sport_id.get("Period", 0)}]
            elif isinstance(sport_id, list):
                # One call covering several boards. Entries are bare IdSports
                # (full game) or {IdSport, Period} dicts — the schedules API
                # answers with one sport block per entry (verified live
                # 2026-08-14: ATP [177, 178] came back as an empty block plus a
                # 12-game block), so periods can be mixed in the same call.
                payload = [
                    {"IdSport": sid["IdSport"], "Period": sid.get("Period", 0)}
                    if isinstance(sid, dict) else {"IdSport": sid, "Period": 0}
                    for sid in sport_id
                ]
            else:
                payload = [{"IdSport": sport_id, "Period": 0}]

            try:
                _, resp, duration = timed_call_api(session.driver, session.current_token, SCHEDULES_URL, payload)
                print(f"📡 Fetched {sport_name} (IdSport={sport_id}) in {duration:.2f}s (ParadiseWager)")
                print(f"   Raw response length: {len(resp)} chars, first 200: {resp[:200]}")

                games = parse_schedules_response(resp)
                live_games.update(games)
                print(f"   → {len(games)} games found for {sport_name}")

            except RuntimeError as e:
                err = str(e)
                if "SERVER_500" in err or "AUTH_EXPIRED" in err:
                    print(f"❌ Fetch error: {err} - will relogin (ParadiseWager)")
                    raise
                print(f"⚠️ Error fetching {sport_name}: {err}")

            except Exception as e:
                print(f"❌ Unexpected error fetching {sport_name}: {e}")

        print(f"📊 Fetched {len(live_games)} total live games (ParadiseWager)")
        return live_games


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def match_game(payload, live_games):
    """Match payload to a live game. Returns (game, None) or (None, mismatches)."""
    print("🔎 Matching payload (PW):", json.dumps(payload)[:200])

    match_id = payload.get("match_id")
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    game = live_games.get(match_id)
    if not game:
        print(f"❌ No game found with match_id: {match_id}")
        print(f"   Available match_ids: {list(live_games.keys())[:10]}...")
        return None, [{"error": f"match_id {match_id} not found in live data", "match_id": match_id}]

    visitor_name, home_name = get_team_names(game)
    bet_type = bet_to_place.get("type")
    team = normalize_team(bet_to_place.get("team"))
    expected_odds = bet_to_place.get("odds")
    expected_handicap = bet_to_place.get("handicap")

    if isinstance(expected_odds, str):
        try:
            expected_odds = int(expected_odds)
        except ValueError:
            pass

    wager_id, actual_handicap, actual_odds = None, None, None
    all_lines = get_all_lines(game, bet_type, team)

    for w_id, hcap, odds in all_lines:
        hcap_ok = True if expected_handicap is None else (
            abs(float(hcap) - float(expected_handicap)) < 0.01
            if hcap is not None else False
        )
        odds_ok = (
            int(odds) == int(expected_odds)
            if (expected_odds is not None and odds is not None)
            else (expected_odds is None)
        )
        odds_bet = False
        if not odds_ok and expected_odds is not None and odds is not None:
            if not is_aggregator_bet:
                odds_bet = int(odds) >= int(expected_odds)

        if hcap_ok and (odds_ok or odds_bet):
            wager_id, actual_handicap, actual_odds = w_id, hcap, odds
            break

    # If no line matched across all options, fall back to base line for mismatch reporting
    if wager_id is None:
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

    print(f"\n🎲 Game gn: {match_id}")
    print(f"Visitor: {visitor_name}")
    print(f"Home: {home_name}")
    print(f"Bet Type: {bet_type} | Team: {team} (normalized) | Aggregator: {is_aggregator_bet}")
    print(f"Expected Odds: {format_odds(expected_odds)} | Actual: {format_odds(actual_odds)}")
    print(f"Expected Handicap: {expected_handicap} | Actual: {actual_handicap}")
    print(f"Wager ID: {wager_id}")
    print(f"Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("✅ Game matched! (ParadiseWager)")
        return game, None

    mismatches = [{
        "match_id": match_id,
        "teams": [visitor_name, home_name],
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
    """Match game with retries + tolerance check."""
    last_mismatch = None
    last_game = None

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"🏀 Fetching only {sport_name} games (ParadiseWager)")

    for attempt in range(1, max_retries + 1):
        print(f"\n🔍 Match attempt {attempt}/{max_retries} (real-time fetch, ParadiseWager)")

        try:
            live_games = fetch_live_games(sport=sport_name)
            game, mismatches = match_game(payload, live_games)

            if game:
                return game, None, attempt

            last_mismatch = mismatches
            match_id = payload.get("match_id")
            if match_id in live_games:
                last_game = live_games[match_id]

            if mismatches and any("not found" in str(m.get("error", "")).lower() for m in mismatches):
                print("❌ Game doesn't exist - returning immediately (no retries)")
                return None, last_mismatch, attempt

            # Tolerance check on every attempt (skip aggregator)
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