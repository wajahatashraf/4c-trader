# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games, match game to payload, retry matching
# ─────────────────────────────────────────────────────────────

import json
import time

from browser import timed_call_api
from config import LINES_URL, SPORT_VALUES, SPORT_ALIASES
from odds import format_odds, odds_within_tolerance, extract_line_data
from session import lock, relogin, create_new_driver, get_driver_generation


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None):
    """
    Fetch fresh game data in real-time.
    If sport is provided, only fetch that sport. Otherwise fetch all sports.
    Returns a dict of {match_id: game_data}
    """
    import session  # import module to read current driver/token

    with lock:
        if session.driver is None:
            create_new_driver()

        live_games = {}

        # Resolve sport aliases (e.g. "NHLS" → ["NHL", "NHL-OT"])
        if sport and sport in SPORT_ALIASES:
            alias_sports = SPORT_ALIASES[sport]
            sports_to_fetch = {s: SPORT_VALUES[s] for s in alias_sports if s in SPORT_VALUES}
            print(f"🔀 Sport alias '{sport}' → fetching {list(sports_to_fetch.keys())}")
        elif sport and sport in SPORT_VALUES:
            sports_to_fetch = {sport: SPORT_VALUES[sport]}
        else:
            sports_to_fetch = SPORT_VALUES

        for sport_name, value in sports_to_fetch.items():
            payload = {
                "menuItems": [{
                    "idSport": value,
                    "token": session.current_token or "",
                }],
                "iscontest": False,
                "wagerTypeInfo": "1",
                "isRefresh": False,
                "contestOrderBy": 0,
                "isContestRelated": False,
                "specialEvent": None,
                "getOnlyPeriods": False,
            }

            try:
                _, resp, duration = timed_call_api(session.driver, LINES_URL, payload)
                print(f"📡 Fetched {sport_name} data in {duration:.2f}s")

                data = json.loads(json.loads(resp)["d"])

                if data.get("token"):
                    session.current_token = data["token"]

                for item in data.get("lines", []):
                    if item.get("eventtype") == 2 and item.get("sides"):
                        live_games[item["matchId"]] = item

            except RuntimeError as e:
                err = str(e)
                if "SERVER_500" in err or "AUTH_EXPIRED" in err:
                    print(f"❌ Fetch error: {err} — caller will handle retry/relogin")
                    raise
                print(f"⚠️ Error fetching {sport_name}: {err}")

            except Exception as e:
                print(f"❌ Unexpected error fetching {sport_name}: {e}")

        print(f"📊 Fetched {len(live_games)} live games")
        return live_games


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def _find_game_by_rotation(live_games, rotation):
    """Scan live games for one whose sides contain the given rotation number."""
    try:
        rot_target = int(rotation)
    except (TypeError, ValueError):
        return None
    for g in live_games.values():
        for side in g.get("sides", []):
            try:
                if int(side.get("rotation")) == rot_target:
                    return g
            except (TypeError, ValueError):
                continue
    return None


def match_game(payload, live_games):
    """Match payload to a live game. Returns (game, None) or (None, mismatches)."""
    print("🔎 Matching payload:", payload)

    match_id = payload.get("match_id")
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    # Rotation fallback — accept from top-level or inside bet_to_place
    rotation = payload.get("rotation") or bet_to_place.get("rotation")

    game = live_games.get(match_id) if match_id is not None else None

    if not game and rotation is not None:
        game = _find_game_by_rotation(live_games, rotation)
        if game:
            match_id = game.get("matchId", match_id)
            print(f"🔁 Resolved match via rotation {rotation} → matchId {match_id}")

    if not game:
        if match_id is None and rotation is None:
            print("❌ Neither match_id nor rotation provided")
            return None, [{"error": "match_id or rotation required"}]
        print(f"❌ No game found (match_id={match_id}, rotation={rotation})")
        print(f"   Available match_ids: {list(live_games.keys())[:10]}...")
        return None, [{
            "error": f"match_id {match_id} / rotation {rotation} not found in live data",
            "match_id": match_id,
            "rotation": rotation,
        }]

    sides = game["sides"]
    v = min(sides, key=lambda x: int(x["rotation"]))
    h = max(sides, key=lambda x: int(x["rotation"]))

    bet_type = bet_to_place.get("type")
    team = bet_to_place.get("team")
    expected_odds = bet_to_place.get("odds")
    expected_handicap = bet_to_place.get("handicap")

    # Get actual values via extract_line_data
    _, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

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
        if is_aggregator_bet:
            odds_better = False
        else:
            odds_better = int(actual_odds) >= int(expected_odds)

    print(f"\n🎲 Game matchId: {game['matchId']}")
    print(f"Visitor: {v['name']} (rot: {v['rotation']})")
    print(f"Home: {h['name']} (rot: {h['rotation']})")
    print(f"Bet Type: {bet_type} | Team: {team} | Aggregator: {is_aggregator_bet}")
    print(f"Expected Odds: {format_odds(expected_odds)} | Actual: {format_odds(actual_odds)}")
    print(f"Expected Handicap: {expected_handicap} | Actual: {actual_handicap}")
    print(f"Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("✅ Game matched!")
        return game, None

    mismatches = [{
        "match_id": match_id,
        "teams": [v.get("name", ""), h.get("name", "")],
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
    """
    Fetch fresh data and try to match the game.
    Retries on odds mismatch (refetch without relogin).
    Returns immediately if game not found.

    Error handling:
        - AUTH_EXPIRED → relogin immediately (session is genuinely bad).
        - SERVER_500 → fast retry on the first occurrence (no relogin),
          since these are usually transient NullReferenceExceptions on
          Betwar's side that resolve on their own. If we see a SECOND
          SERVER_500 in the same bet attempt, fall back to a relogin
          as a last-ditch attempt before giving up.
    """
    last_mismatch = None
    last_game = None
    server_500_count = 0

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"🏀 Fetching only {sport_name} games")

    for attempt in range(1, max_retries + 1):
        print(f"\n🔍 Match attempt {attempt}/{max_retries} (real-time fetch)")

        # Capture generation before fetch so relogin knows if driver changed
        gen_before = get_driver_generation()

        try:
            live_games = fetch_live_games(sport=sport_name)
            game, mismatches = match_game(payload, live_games)

            if game:
                return game, None

            last_mismatch = mismatches

            # Prefer the match_id that match_game resolved (handles rotation-only payloads)
            resolved_match_id = (mismatches[0].get("match_id") if mismatches else None) \
                or payload.get("match_id")
            if resolved_match_id in live_games:
                last_game = live_games[resolved_match_id]

            if mismatches and any("not found" in str(m.get("error", "")).lower() for m in mismatches):
                print("❌ Game doesn't exist - returning immediately (no retries)")
                return None, last_mismatch

            # Tolerance check on every attempt (skip aggregator)
            is_aggregator_bet = payload.get("is_aggregator_bet", False)
            if mismatches and last_game and not is_aggregator_bet:
                m = mismatches[0]
                if (
                    m.get("handicap_match", False)
                    and not m.get("odds_better", False)
                    and odds_within_tolerance(
                        m.get("actual_odds"), m.get("expected_odds"), tolerance=3
                    )
                ):
                    print(
                        f"⚡ Odds within 3-cent tolerance "
                        f"({format_odds(m['expected_odds'])} → {format_odds(m['actual_odds'])}) "
                        f"— accepting new odds and placing bet"
                    )
                    return last_game, None

            if attempt < max_retries:
                print(f"⚠️ Odds mismatch → refetching fresh data (attempt {attempt + 1}/{max_retries})...")
                time.sleep(0.5)

        except RuntimeError as e:
            err = str(e)
            if "AUTH_EXPIRED" in err:
                print(f"⚠️ AUTH_EXPIRED → relogin")
                relogin(failed_generation=gen_before)
                time.sleep(2)
            elif "SERVER_500" in err:
                server_500_count += 1
                if server_500_count >= 2:
                    # Persistent 500 — relogin as a last-ditch effort.
                    print(f"⚠️ SERVER_500 persisting ({server_500_count}x) → relogin before retry")
                    relogin(failed_generation=gen_before)
                    time.sleep(2)
                else:
                    # Single transient 500 — quick retry without burning a relogin.
                    print(f"⚠️ SERVER_500 (count={server_500_count}) → quick retry (no relogin)")
                    time.sleep(1)
            else:
                print(f"❌ Fetch error: {err}")
                last_mismatch = [{"error": str(e)}]
                if attempt < max_retries:
                    relogin(failed_generation=gen_before)
                    time.sleep(2)

    if last_game:
        print("⛔ Odds still worse after all retries - bet will NOT be placed")
        return None, last_mismatch

    print("⛔ Match failed after retries - game not found")
    return None, last_mismatch