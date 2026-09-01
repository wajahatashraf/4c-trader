# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games, match game to payload, retry matching
# ─────────────────────────────────────────────────────────────

import json
import time

from browser import timed_call_api
from config import SCHEDULE_URL, SPORT_VALUES, SPORT_ALIASES
from matcher import resolve_s411_game, tolerance_for
from odds import format_odds, odds_within_tolerance, extract_line_data, find_matching_line, extract_from_line
from session import lock, relogin, create_new_driver, get_driver_generation


# ═══════════════════════════════════════════════════════════════
#  PARSE SCHEDULE RESPONSE
# ═══════════════════════════════════════════════════════════════

def _ensure_list(obj):
    """Ensure an object is a list (handle single-item dict from JSON APIs)."""
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    return [obj]


def _schedule_payload(leagues_id_list):
    """The GetSchedule request body for one `LeaguesIdList` value."""
    return {
        "o": {
            "BORequestData": {
                "BOParameters": {
                    "BORt": {},
                    "LeaguesIdList": leagues_id_list,
                    "LanguageId": "0",
                    "LineStyle": "E",
                    "LinkDeriv": "true",
                    "ScheduleType": "american",
                }
            }
        }
    }


def probe_leagues(leagues_id_list=""):
    """READ-ONLY: ask GetSchedule for `leagues_id_list` and report what came
    back, grouped by the games' own `idlg`.

    This exists to discover `LeaguesIdList` ids. SPORT_VALUES was hand-built
    from ids read off the site (NBA 3, NHL 7, MLB 5, WORLD-CUP 12641), and a
    league missing from it has no board to fetch — so hedges for it cannot
    match. Point this at a candidate id (or "" to see what the account returns
    by default) and read the ids straight off the response.
    """
    import session

    with lock:
        if session.driver is None:
            create_new_driver()

        _, resp, duration = timed_call_api(session.driver, SCHEDULE_URL, _schedule_payload(leagues_id_list))

    games, _ = _parse_schedule_response(resp)

    by_league = {}
    for g in games.values():
        key = str(g.get("idlg", "?"))
        entry = by_league.setdefault(
            key, {"idlg": key, "idspt": g.get("idspt"), "games": 0, "sample": None}
        )
        entry["games"] += 1
        if entry["sample"] is None:
            entry["sample"] = f'{g.get("vtm", "?")} @ {g.get("htm", "?")}'

    return {
        "requested": leagues_id_list,
        "duration_s": round(duration, 2),
        "total_games": len(games),
        "leagues": sorted(by_league.values(), key=lambda e: -e["games"]),
    }


def _parse_schedule_response(resp_text):
    """
    Parse the Sports411 GetSchedule response and return a flat dict of games:
    {idgm: game_data}

    Also builds an internal UUID→idgm index so callers can look up games by UUID.

    Response structure:
      response["Schedule"]["Data"]["Leagues"]["League"]
        -> League[]["dateGroup"]
        -> dateGroup[]["game"]
        -> game[] (each has idgm, htm, vtm, uuid, Derivatives.line[], etc.)
    """
    games = {}
    uuid_index = {}   # uppercase UUID → idgm
    try:
        data = json.loads(resp_text)
        schedule = data.get("Schedule", {})
        schedule_data = schedule.get("Data", {})
        leagues_root = schedule_data.get("Leagues", {})
        leagues = _ensure_list(leagues_root.get("League", []))

        for league in leagues:
            date_groups = _ensure_list(league.get("dateGroup", []))
            for dg in date_groups:
                game_list = _ensure_list(dg.get("game", []))
                for game in game_list:
                    idgm = str(game.get("idgm", ""))
                    if idgm:
                        games[idgm] = game
                        # Index by UUID (case-insensitive)
                        game_uuid = game.get("uuid", "")
                        if game_uuid:
                            uuid_index[game_uuid.upper()] = idgm

    except Exception as e:
        print(f"❌ Failed to parse schedule response: {e}")

    return games, uuid_index


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None, league_ids=None):
    """
    Fetch fresh game data in real-time from Sports411 GetSchedule API.
    If sport is provided, only fetch that sport. Otherwise fetch all sports.
    `league_ids` overrides both: fetch exactly those boards, which is how a
    catalogue-resolved game is read (its league may have no SPORT_VALUES entry
    at all). Ids are sent as ONE comma-separated list — GetSchedule accepts
    that, so N boards cost one round trip.
    Returns (dict of {idgm: game_data}, dict of {uuid_upper: idgm})
    """
    import session  # import module to read current driver

    with lock:
        if session.driver is None:
            create_new_driver()

        live_games = {}
        all_uuid_index = {}

        # Resolve sport aliases
        if league_ids:
            sports_to_fetch = {"catalog": ",".join(str(i) for i in league_ids)}
        elif sport and sport in SPORT_ALIASES:
            alias_sports = SPORT_ALIASES[sport]
            sports_to_fetch = {s: SPORT_VALUES[s] for s in alias_sports if s in SPORT_VALUES}
            print(f"🔀 Sport alias '{sport}' → fetching {list(sports_to_fetch.keys())}")
        elif sport and sport in SPORT_VALUES:
            sports_to_fetch = {sport: SPORT_VALUES[sport]}
        else:
            sports_to_fetch = SPORT_VALUES

        for sport_name, league_id in sports_to_fetch.items():
            payload = _schedule_payload(league_id)

            try:
                _, resp, duration = timed_call_api(session.driver, SCHEDULE_URL, payload)
                print(f"📡 Fetched {sport_name} (leagueId={league_id}) data in {duration:.2f}s")

                parsed, uuid_idx = _parse_schedule_response(resp)
                live_games.update(parsed)
                all_uuid_index.update(uuid_idx)
                print(f"   → {len(parsed)} games")

            except RuntimeError as e:
                err = str(e)
                if "SERVER_500" in err or "AUTH_EXPIRED" in err:
                    print(f"❌ Fetch error: {err} - will relogin")
                    raise
                print(f"⚠️ Error fetching {sport_name}: {err}")

            except Exception as e:
                print(f"❌ Unexpected error fetching {sport_name}: {e}")

        print(f"📊 Total fetched: {len(live_games)} live games")
        return live_games, all_uuid_index


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def _resolve_match_id(payload, live_games, uuid_index=None, quiet=False):
    """Resolve the payload's game identity to a Sports411 idgm.

    Precedence: `uuid` → `match_id` → `fourc_game_id`. The last one is resolved
    against the schedule that was JUST fetched, using the same team-name +
    start-time rules /api/matched-games reports on, so a caller that only knows
    a 4Casters game id never has to carry Sports411 identifiers.

    Returns (match_id, error_dict | None). An identity that cannot be resolved is
    an error — never a fallback to some other game on the board.
    """
    def say(msg):
        if not quiet:
            print(msg)

    match_id = payload.get("match_id")
    match_id = str(match_id) if match_id is not None else ""
    payload_uuid = (payload.get("uuid") or "").strip().upper()

    # ── Resolve UUID to match_id if provided ──
    if payload_uuid and uuid_index:
        resolved_id = uuid_index.get(payload_uuid)
        if not resolved_id:
            say(f"❌ No game found with UUID: {payload_uuid}")
            return "", {"error": f"UUID {payload_uuid} not found in live data", "uuid": payload_uuid}
        say(f"🔗 UUID {payload_uuid} → resolved to match_id {resolved_id}")
        return resolved_id, None

    if match_id:
        return match_id, None

    # ── Resolve a 4Casters game id by team name + start time ──
    fourc_game = payload.get("_fourc_game")
    if fourc_game:
        sg, reason = resolve_s411_game(
            fourc_game,
            list(live_games.values()),
            tolerance_minutes=tolerance_for(fourc_game.get("league")),
        )
        if not sg:
            say(f"❌ 4C game {fourc_game.get('id')} not matched: {reason}")
            return "", {
                "error": f"4C game {fourc_game.get('id')} not found on the Sports411 board: {reason}",
                "fourc_game_id": fourc_game.get("id"),
                "teams": [fourc_game.get("away_name"), fourc_game.get("home_name")],
            }
        resolved_id = str(sg.get("idgm"))
        # Write it back: downstream code keys the odds-mismatch classifier and
        # the notifications off payload["match_id"], so without this a
        # fourc_game_id request that FOUND its game but lost on odds would be
        # reported as "no matching game" (404, oddsDifferent: false) instead of
        # the odds move it actually was.
        payload["match_id"] = resolved_id
        say(
            f"🔗 4C game {fourc_game.get('id')} "
            f"({fourc_game.get('away_name')} @ {fourc_game.get('home_name')}) "
            f"→ match_id {resolved_id}"
        )
        return resolved_id, None

    return match_id, None


def match_game(payload, live_games, uuid_index=None):
    """Match payload to a live game. Returns (game, None) or (None, mismatches)."""
    print("🔎 Matching payload:", payload)

    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    match_id, identity_error = _resolve_match_id(payload, live_games, uuid_index)
    if identity_error:
        return None, [identity_error]

    game = live_games.get(match_id)
    if not game:
        print(f"❌ No game found with match_id: {match_id}")
        print(f"   Available match_ids: {list(live_games.keys())[:10]}...")
        return None, [{"error": f"match_id {match_id} not found in live data", "match_id": match_id}]

    htm = game.get("htm", "Home")
    vtm = game.get("vtm", "Visitor")

    bet_type = (bet_to_place.get("type") or "").lower()
    team = (bet_to_place.get("team") or "").lower()
    expected_odds = bet_to_place.get("odds")
    expected_handicap = bet_to_place.get("handicap")

    _, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

    print(f"\n🎲 Game matchId: {match_id}")
    print(f"Visitor: {vtm} | Home: {htm}")
    print(f"Bet Type: {bet_type} | Team: {team} | Aggregator: {is_aggregator_bet}")
    print(f"Expected Odds: {format_odds(expected_odds)} | Main line: {format_odds(actual_odds)}")
    print(f"Expected Handicap: {expected_handicap} | Main line: {actual_handicap}")

    # ── Check derivative lines first ──
    # If the exact handicap+odds appear in any derivative, it's a match regardless of main line
    if expected_handicap is not None or expected_odds is not None:
        matched_line, matched_index = find_matching_line(game, bet_type, team, expected_handicap, expected_odds)
        deriv_handicap, deriv_odds = extract_from_line(matched_line, bet_type, team)
        h_exact = (expected_handicap is None or
                   (deriv_handicap is not None and abs(float(deriv_handicap) - float(expected_handicap)) < 0.01))
        o_exact = (expected_odds is None or
                   (deriv_odds is not None and int(deriv_odds) == int(expected_odds)))
        if h_exact and o_exact:
            print(f"✅ Game matched via derivative index={matched_index} "
                  f"(handicap={deriv_handicap}, odds={format_odds(deriv_odds)})")
            return game, None

    # ── Fall back to main-line comparison ──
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

    print(f"Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("✅ Game matched!")
        return game, None

    mismatches = [{
        "match_id": match_id,
        "teams": [vtm, htm],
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
    Returns immediately if game not found.
    Only retries on odds mismatch.
    """
    last_mismatch = None
    last_game = None

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"🏀 Fetching only {sport_name} games")

    for attempt in range(1, max_retries + 1):
        print(f"\n🔍 Match attempt {attempt}/{max_retries} (real-time fetch)")

        gen_before = get_driver_generation()

        try:
            live_games, uuid_index = fetch_live_games(
                sport=sport_name, league_ids=payload.get("_league_ids")
            )
            game, mismatches = match_game(payload, live_games, uuid_index=uuid_index)

            if game:
                return game, None

            last_mismatch = mismatches

            # Resolve effective match_id (could come from uuid or fourc_game_id)
            effective_match_id, _ = _resolve_match_id(
                payload, live_games, uuid_index, quiet=True
            )

            if effective_match_id in live_games:
                last_game = live_games[effective_match_id]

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
            if "AUTH_EXPIRED" in err or "SERVER_500" in err:
                print(f"⚠️ Auth/Server error: {err} → relogin")
                relogin(failed_generation=gen_before)
                time.sleep(2)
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