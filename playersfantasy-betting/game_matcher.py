# game_matcher.py
# ─────────────────────────────────────────────────────────────
# Fetch live games from PlayerFantasy (HTML scraping via
# ASP.NET form POSTs), match game to bet payload, retry
# ─────────────────────────────────────────────────────────────

import json
import re
import time

from bs4 import BeautifulSoup

import timings
from browser import (
    navigate_to_sports_page,
    extract_aspnet_fields,
    js_post_form,
)
from config import (
    PF_SPORTS_URL,
    PF_SPORT_LEAGUES,
    PF_SECTION_GROUPS,
    SPORT_ALIASES,
)
from odds import format_odds, odds_within_tolerance, extract_line_data
from session import lock, relogin, create_new_driver


# ═══════════════════════════════════════════════════════════════
#  HTML PARSING (reused from scraper's pf_helper.py)
# ═══════════════════════════════════════════════════════════════

def parse_schedule_html(html):
    """
    Parse a SplitSchedule/CreateWager response into a list of game dicts.
    Each game has: game_id, date, time, visitor{}, home{}
    """
    soup = BeautifulSoup(html, "html.parser")
    games = []

    schedule_divs = soup.find_all("div", class_=re.compile(r"ScheduleGame(Even|Over)"))

    for game_div in schedule_divs:
        rows = game_div.find_all("div", class_="row", recursive=False)
        if len(rows) < 2:
            continue

        visitor = _parse_team_row(rows[0], is_visitor=True)
        home = _parse_team_row(rows[1], is_visitor=False)

        if not visitor or not home:
            continue

        game_id = visitor.get("_game_id") or home.get("_game_id")
        if not game_id:
            continue

        games.append({
            "game_id": game_id,
            "date": visitor.get("date", ""),
            "time": home.get("time", ""),
            "visitor": visitor,
            "home": home,
        })

    return games


def _parse_team_row(row, is_visitor=True):
    """Parse a single team row from the schedule HTML."""
    data = {}

    # Date or Time
    date_col = row.find("div", class_="col-2")
    if date_col:
        text = date_col.get_text(strip=True)
        if is_visitor:
            data["date"] = text
        else:
            data["time"] = text

    # Team name + rotation + pitcher
    team_col = row.find("div", class_="col-4")
    if team_col:
        team_text = team_col.get_text(strip=True)
        rot_match = re.match(r"(\d{2,5})\s+(.+?)(?:\s*$)", team_text)
        if rot_match:
            data["rotation"] = int(rot_match.group(1))
            rest = rot_match.group(2)
        else:
            rest = team_text

        pitcher_span = team_col.find("span", class_=re.compile(r"float-end"))
        if pitcher_span:
            data["pitcher"] = pitcher_span.get_text(strip=True)
            if data["pitcher"] in rest:
                rest = rest.replace(data["pitcher"], "").strip()

        data["name"] = rest.strip()

    # Betting lines (checkboxes)
    bet_cols = row.find_all("div", class_="col-2")
    bet_cols_with_cb = [c for c in bet_cols if c.find("input", {"type": "checkbox"})]

    for col in bet_cols_with_cb:
        cb = col.find("input", {"type": "checkbox"})
        if not cb:
            continue
        value = cb.get("value", "")
        parts = value.split("_")
        if len(parts) != 4:
            continue

        bet_code = int(parts[0])
        data["_game_id"] = parts[1]

        try:
            odds_val = int(parts[3])
        except ValueError:
            odds_val = parts[3]
        try:
            base_val = float(parts[2])
        except ValueError:
            base_val = parts[2]

        # 0=visitor spread, 1=home spread, 2=over, 3=under, 4=visitor ML, 5=home ML
        if bet_code in (4, 5):
            data["moneyline"] = {"odds": odds_val, "value": value}
        elif bet_code == 2:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "over", "value": value}
        elif bet_code == 3:
            data["total"] = {"line": abs(base_val), "odds": odds_val, "side": "under", "value": value}
        elif bet_code in (0, 1):
            data["spread"] = {"line": base_val, "odds": odds_val, "value": value}

    return data


# ═══════════════════════════════════════════════════════════════
#  FETCH LIVE GAMES FROM PF
# ═══════════════════════════════════════════════════════════════

def fetch_live_games(sport=None):
    """
    Fetch fresh game data from PlayerFantasy in real-time.

    Flow:
        1. Load CreateSports.aspx (get ViewState)
        2. POST with league checkboxes + Continue button
        3. Parse returned HTML for games

    If sport is provided, only fetch that sport's section.
    Returns: {game_id: game_dict}
    """
    import session

    with lock:
        if session.driver is None:
            create_new_driver()

        live_games = {}

        # Determine which sections to fetch
        if sport:
            sport_upper = sport.upper()
            # Resolve aliases
            if sport_upper in SPORT_ALIASES:
                league_keys = SPORT_ALIASES[sport_upper]
            elif sport_upper in PF_SPORT_LEAGUES:
                league_keys = [sport_upper]
            else:
                print(f"[PF] ⚠️ Unknown sport: {sport_upper}")
                return {}

            # Group by section
            sections_to_fetch = {}
            for lk in league_keys:
                if lk in PF_SPORT_LEAGUES:
                    lid, idx = PF_SPORT_LEAGUES[lk]
                    sections_to_fetch.setdefault(idx, []).append((lk, lid))
        else:
            sections_to_fetch = PF_SECTION_GROUPS

        try:
            # Step 1: Load sports page to get ViewState
            with timings.timed("m_sports_get"):
                sports_html = navigate_to_sports_page(session.driver)
            with timings.timed("m_parse"):
                aspnet_fields = extract_aspnet_fields(sports_html)
                sports_soup = BeautifulSoup(sports_html, "html.parser")

            # Step 2: Fetch each section
            for continue_idx, league_list in sections_to_fetch.items():
                # Verify leagues exist on page
                active_leagues = []
                for league_key, league_id in league_list:
                    cb = sports_soup.find("input", {"name": f"lg_{league_id}"})
                    if cb:
                        active_leagues.append((league_key, league_id))
                    else:
                        print(f"[PF] ⚠️ {league_key} (lg_{league_id}) not on sports page")

                if not active_leagues:
                    continue

                # Build POST form data
                continue_name = f"ctl00$WagerContent$btn_Continue_{continue_idx}"
                form_data = {
                    "__EVENTTARGET": "",
                    "__EVENTARGUMENT": "",
                    "__VIEWSTATE": aspnet_fields.get("__VIEWSTATE", ""),
                    "__VIEWSTATEGENERATOR": aspnet_fields.get("__VIEWSTATEGENERATOR", ""),
                    "__EVENTVALIDATION": aspnet_fields.get("__EVENTVALIDATION", ""),
                    continue_name: "Continue",
                }
                for _, lid in active_leagues:
                    form_data[f"lg_{lid}"] = lid

                # POST to get games
                lid_str = ",".join(lid for _, lid in active_leagues)
                print(f"[PF] 📡 Fetching section {continue_idx} (leagues: {lid_str})...")

                _, html, duration = js_post_form(
                    session.driver, f"{PF_SPORTS_URL}?WT=0", form_data
                )
                timings.record("m_section_post", duration)
                print(f"[PF] ✅ Section {continue_idx} fetched in {duration:.2f}s")

                if not html:
                    continue

                # Parse games
                with timings.timed("m_parse"):
                    games = parse_schedule_html(html)
                for game in games:
                    gid = game.get("game_id")
                    if gid:
                        live_games[gid] = game

                print(f"[PF] ⚡ Section {continue_idx}: {len(games)} games parsed")

        except RuntimeError as e:
            err = str(e)
            if "SERVER_500" in err or "AUTH_EXPIRED" in err:
                print(f"[PF] ❌ Fetch error: {err} - will relogin")
                raise
            print(f"[PF] ⚠️ Error fetching games: {err}")
        except Exception as e:
            print(f"[PF] ❌ Unexpected error fetching games: {e}")

        print(f"[PF] 📊 Fetched {len(live_games)} live games")
        return live_games


# ═══════════════════════════════════════════════════════════════
#  MATCH SINGLE GAME
# ═══════════════════════════════════════════════════════════════

def match_game(payload, live_games):
    """
    Match payload to a live PF game.
    Returns (game, None) or (None, mismatches).
    """
    print("[PF] 🔎 Matching payload:", payload)

    match_id = str(payload.get("match_id"))
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator_bet = payload.get("is_aggregator_bet", False)

    game = live_games.get(match_id)
    if not game:
        print(f"[PF] ❌ No game found with game_id: {match_id}")
        print(f"     Available game_ids: {list(live_games.keys())[:10]}...")
        return None, [{"error": f"game_id {match_id} not found in live data", "match_id": match_id}]

    visitor = game["visitor"]
    home = game["home"]

    bet_type = bet_to_place.get("type")
    team = bet_to_place.get("team")
    expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
    expected_handicap = bet_to_place.get("handicap")

    # Get actual values
    checkbox_value, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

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

    print(f"\n[PF] 🎲 Game ID: {game['game_id']}")
    print(f"  Visitor: {visitor.get('name', '')} (rot: {visitor.get('rotation', '')})")
    print(f"  Home:    {home.get('name', '')} (rot: {home.get('rotation', '')})")
    print(f"  Bet Type: {bet_type} | Team: {team} | Aggregator: {is_aggregator_bet}")
    print(f"  Expected Odds: {format_odds(expected_odds)} | Actual: {format_odds(actual_odds)}")
    print(f"  Expected Handicap: {expected_handicap} | Actual: {actual_handicap}")
    print(f"  Handicap match: {handicap_match} | Odds exact: {odds_exact} | Odds better: {odds_better}")
    print(f"  Checkbox value: {checkbox_value}")

    if handicap_match and (odds_exact or odds_better):
        if odds_better:
            print(f"[PF] ✅ Odds improved {format_odds(expected_odds)} → {format_odds(actual_odds)} - placing bet")
        else:
            print("[PF] ✅ Game matched!")
        return game, None

    mismatches = [{
        "match_id": match_id,
        "teams": [visitor.get("name", ""), home.get("name", "")],
        "expected_odds": expected_odds,
        "actual_odds": actual_odds,
        "expected_handicap": expected_handicap,
        "actual_handicap": actual_handicap,
        "handicap_match": handicap_match,
        "odds_exact": odds_exact,
        "odds_better": odds_better,
    }]

    print("[PF] ❌ Odds worse or handicap mismatch - will retry")
    return None, mismatches


# ═══════════════════════════════════════════════════════════════
#  MATCH WITH RETRIES
# ═══════════════════════════════════════════════════════════════

def match_game_with_retry(payload, max_retries=3):
    """
    Fetch fresh data and try to match the game.
    ONLY retries on odds mismatch (refetch without relogin).
    Returns immediately if game not found.
    """
    last_mismatch = None
    last_game = None

    sport_name = payload.get("bet_to_place", {}).get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()
        print(f"[PF] 🏀 Fetching only {sport_name} games")

    for attempt in range(1, max_retries + 1):
        print(f"\n[PF] 🔍 Match attempt {attempt}/{max_retries} (real-time fetch)")

        try:
            live_games = fetch_live_games(sport=sport_name)
            game, mismatches = match_game(payload, live_games)

            if game:
                return game, None

            last_mismatch = mismatches

            match_id = str(payload.get("match_id"))
            if match_id in live_games:
                last_game = live_games[match_id]

            # Game not found — return immediately
            if mismatches and any("not found" in str(m.get("error", "")).lower() for m in mismatches):
                print("[PF] ❌ Game doesn't exist - returning immediately (no retries)")
                return None, last_mismatch

            # Tolerance check (skip aggregator)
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
                        f"[PF] ⚡ Odds within 3-cent tolerance "
                        f"({format_odds(m['expected_odds'])} → {format_odds(m['actual_odds'])}) "
                        f"— accepting and placing bet"
                    )
                    return last_game, None

            if attempt < max_retries:
                print(f"[PF] ⚠️ Odds mismatch → refetching fresh data (attempt {attempt + 1}/{max_retries})...")
                time.sleep(0.5)

        except RuntimeError as e:
            err = str(e)
            if "AUTH_EXPIRED" in err or "SERVER_500" in err:
                print(f"[PF] ⚠️ Auth/Server error: {err} → relogin")
                relogin()
                time.sleep(2)
            else:
                print(f"[PF] ❌ Fetch error: {err}")
                last_mismatch = [{"error": str(e)}]
                if attempt < max_retries:
                    relogin()
                    time.sleep(2)

    if last_game:
        print("[PF] ⛔ Odds still worse after all retries - bet will NOT be placed")
        return None, last_mismatch

    print("[PF] ⛔ Match failed after retries - game not found")
    return None, last_mismatch