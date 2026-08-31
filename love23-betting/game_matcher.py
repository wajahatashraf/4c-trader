# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games, match game to payload, retry matching
# ─────────────────────────────────────────────────────────────

import json
import time

import requests

from config import SCHEDULE_PATH, LEAGUE_CONFIGS, SPORT_ALIASES, WAGER_BASE_URL
from odds import normalize_team, get_team_names, extract_line_data, format_odds, odds_within_tolerance
from session import lock, create_api_client, relogin


# ═══════════════════════════════════════════════════════════════
#  WAGER API HELPERS
# ═══════════════════════════════════════════════════════════════

def wager_post(path, payload, timeout=15):
    """POST to the wager API using the current access token."""
    import session
    session.api.ensure_auth()
    url = f"{WAGER_BASE_URL}{path}"
    headers = {
        "Authorization": f"Bearer {session.api.access_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    print(f"🌐 POST {url}")
    return requests.post(url, json=payload, headers=headers, timeout=timeout)


def wager_get(path, params=None, timeout=15):
    """GET from the wager API using the current access token."""
    import session
    session.api.ensure_auth()
    url = f"{WAGER_BASE_URL}{path}"
    headers = {
        "Authorization": f"Bearer {session.api.access_token}",
        "Accept": "application/json",
    }
    print(f"🌐 GET {url}")
    return requests.get(url, headers=headers, params=params, timeout=timeout)


# ═══════════════════════════════════════════════════════════════
#  PARSE SCHEDULE RESPONSE
# ═══════════════════════════════════════════════════════════════

def parse_schedule_response(schedule_data):
    """
    Parse Love23 /v1/sports/schedule response.
    Response: [{id, name, groups: [{name, games: [{id, rot, vtm, htm, ...}]}]}]
    Returns {game_id_str: game_object}
    """
    live_games = {}

    if isinstance(schedule_data, str):
        schedule_data = json.loads(schedule_data)

    if not isinstance(schedule_data, list):
        schedule_data = [schedule_data] if isinstance(schedule_data, dict) else []

    for league_obj in schedule_data:
        for group in league_obj.get("groups", []):
            for game in group.get("games", []):
                game_id = game.get("id")
                if game_id is not None:
                    live_games[str(game_id)] = game

    return live_games


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None):
    """Fetch fresh game data → {game_id_str: game_data}."""
    import session

    with lock:
        if session.api is None:
            create_api_client()

        live_games = {}

        if sport and sport in SPORT_ALIASES:
            alias_sports = SPORT_ALIASES[sport]
            leagues_to_fetch = {s: LEAGUE_CONFIGS[s] for s in alias_sports if s in LEAGUE_CONFIGS}
            print(f"🔀 Sport alias '{sport}' → fetching {list(leagues_to_fetch.keys())}")
            if not leagues_to_fetch:
                # Alias target not mapped (yet) — fall back to everything
                # rather than asking the book for leagueIds="".
                print(f"⚠️ Alias '{sport}' resolved to no configured league — fetching all")
                leagues_to_fetch = LEAGUE_CONFIGS
        elif sport and sport in LEAGUE_CONFIGS:
            leagues_to_fetch = {sport: LEAGUE_CONFIGS[sport]}
        else:
            leagues_to_fetch = LEAGUE_CONFIGS

        all_league_ids = ",".join(leagues_to_fetch.values())

        try:
            start = time.time()
            schedule_data = session.api.schedule(league_ids=all_league_ids, timeout=20)
            duration = time.time() - start

            print(f"📡 Fetched schedule (leagues={all_league_ids}) in {duration:.2f}s (Love23)")

            games = parse_schedule_response(schedule_data)
            live_games.update(games)
            print(f"   → {len(games)} games found")

        except Exception as e:
            err = str(e)
            print(f"❌ Fetch error: {err}")
            if "401" in err or "403" in err or "Unauthorized" in err:
                raise RuntimeError("AUTH_EXPIRED")
            elif "429" in err:
                print("⚠️ Rate limited (429) — forcing relogin")
                raise RuntimeError("AUTH_EXPIRED")
            elif "500" in err:
                raise RuntimeError("SERVER_500")
            else:
                raise RuntimeError(f"FETCH_ERROR: {err}")

        print(f"📊 Fetched {len(live_games)} total games (Love23)")
        return live_games


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def match_game(payload, live_games):
    """Match payload to a live game. Returns (game, None) or (None, mismatches)."""
    print("🔎 Matching payload (L23):", json.dumps(payload)[:200])

    match_id = payload.get("match_id")
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    game = live_games.get(str(match_id)) or live_games.get(match_id)
    if not game:
        print(f"❌ No game found with match_id: {match_id}")
        print(f"   Available IDs: {list(live_games.keys())[:10]}...")
        return None, [{"error": f"match_id {match_id} not found in live data", "match_id": match_id}]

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

    print(f"\n🎲 GameID: {match_id}")
    print(f"Team1 (visitor): {team1_name}")
    print(f"Team2 (home): {team2_name}")
    print(f"Bet Type: {bet_type} | Team: {team} (normalized) | Aggregator: {is_aggregator_bet}")
    print(f"Expected Odds: {format_odds(expected_odds)} | Actual: {format_odds(actual_odds)}")
    print(f"Expected Handicap: {expected_handicap} | Actual: {actual_handicap}")
    print(f"Rotation: {wager_id}")
    print(f"Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("✅ Game matched! (Love23)")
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

def match_game_with_retry(payload, max_retries=5):
    """
    Returns (game, mismatch_list, attempts_made).
    - On success: (game, None, attempts)
    - On failure: (None, mismatch_list, attempts)
    """
    last_mismatch = None
    last_game = None

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"🏀 Fetching only {sport_name} games (Love23)")

    for attempt in range(1, max_retries + 1):
        print(f"\n🔍 Match attempt {attempt}/{max_retries} (real-time fetch, Love23)")

        try:
            live_games = fetch_live_games(sport=sport_name)

            # 0 games → likely stale session
            if len(live_games) == 0:
                print(f"⚠️ Schedule returned 0 games — likely stale session, forcing relogin")
                relogin()
                time.sleep(1.5)
                live_games = fetch_live_games(sport=sport_name)
                if len(live_games) == 0 and attempt < max_retries:
                    print(f"⚠️ Still 0 games after relogin — will retry")
                    time.sleep(2)
                    continue
                elif len(live_games) == 0:
                    print("❌ Still 0 games after relogin on final attempt — giving up")
                    return None, [{"error": "Schedule returned 0 games even after relogin",
                                   "match_id": payload.get("match_id")}], attempt

            game, mismatches = match_game(payload, live_games)

            if game:
                return game, None, attempt

            last_mismatch = mismatches
            match_id = str(payload.get("match_id"))
            if match_id in live_games:
                last_game = live_games[match_id]

            # Game not in API at all
            if mismatches and any("not found" in str(m.get("error", "")).lower() for m in mismatches):
                if len(live_games) > 0:
                    print(f"❌ Game doesn't exist (have {len(live_games)} games but match_id not found)")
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
                time.sleep(1)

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