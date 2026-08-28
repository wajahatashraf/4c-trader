# bet_placer.py
# ─────────────────────────────────────────────────────────────
# Bet placement (SendBets) + retry helpers
# ─────────────────────────────────────────────────────────────

import json
import random
import time
import uuid as uuid_lib

from browser import timed_call_api, get_session_id, extract_rtqname
from config import (
    WAGER_URL, SETRT_URL, GETMAXRISK_URL, USEFREEPLAYS_URL, USER_ID, SPORT_META,
    ACTION_GROSS_UP,
)
from game_matcher import fetch_live_games
from odds import format_odds, odds_within_tolerance, extract_line_data, calculate_win, find_matching_line, extract_from_line, normalize_team
from session import lock, relogin, get_driver_generation
from telegram import (
    send_telegram_message,
    send_failed_bet_message,
    send_bet_success_notification,
    send_bet_failure_notification,
)


# ═══════════════════════════════════════════════════════════════
#  BET PAYLOAD BUILDERS
# ═══════════════════════════════════════════════════════════════

def _ensure_list(obj):
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    return [obj]


def apply_action_gross_up(bet_to_place, gross_up=None):
    """Gross a requested ACTION up to the wager that buys it, in place.

    This is a 90% action account: callers ask for the action they want and this
    turns it into face value (ACTION_GROSS_UP, 1.09 by default — "$100 of action
    needs $109 bet"). Callers never have to know the account's rate.

    IDEMPOTENT, and that matters: `place_bet` recurses on retry with the same
    dict, so a plain multiply would compound to 1.09^attempt. The originally
    requested action is stashed under `_requested_action` and the wager is always
    derived from THAT, never from the current amount.
    """
    rate = ACTION_GROSS_UP if gross_up is None else gross_up

    if "_requested_action" not in bet_to_place:
        bet_to_place["_requested_action"] = float(bet_to_place.get("amount", 0) or 0)

    requested = float(bet_to_place["_requested_action"])
    grossed = round(requested * rate, 2)

    if grossed != bet_to_place.get("amount"):
        print(f"💵 action ${requested} → wager ${grossed} (x{rate}, 90% action account)")

    bet_to_place["amount"] = grossed
    return bet_to_place


# Sports411 play-type codes embedded in betId: {idgm}_{idlg}_{play}_{fam}_{idx}
# Observed from browser: spread_home=1, spread_visitor=0, total_visitor(over)=2, total_home(under)=3, moneyline_visitor=4, moneyline_home=5
# Soccer 1X2 reuses moneyline home=5 / visitor=4 and adds draw=6 (verified
# read-only via GetMaxRiskAsync + betId scan; draw price lives in `drawoddst`).
# Following the bone/paradise convention, 3-way is just bet_type="moneyline"
# with team="draw" as a third value (aliases normalized via normalize_team).
_PLAY_VALUES = {
    ("total",     "over"):    "2",
    ("total",     "under"):   "3",
    ("total",     "home"):    "3",   # aggregator uses "home" to mean under
    ("total",     "visitor"): "2",   # aggregator uses "visitor" to mean over
    ("moneyline", "home"):    "5",
    ("moneyline", "visitor"): "4",
    ("moneyline", "draw"):    "6",   # 1X2 soccer draw outcome
    ("spread",    "home"):    "1",
    ("spread",    "visitor"): "0",
}

def _get_play_value(bet_type, team):
    return _PLAY_VALUES.get((bet_type, normalize_team(team)), "0")


def _format_points_for_bet(points, bet_type):
    """Format points display — totals have no + prefix, spreads do."""
    try:
        f = float(points)
        i = int(f)
        val = f if f != i else i
        if bet_type == "total":
            return str(val)
        return f"+{val}" if val >= 0 else str(val)
    except Exception:
        return str(points)


def _build_derivatives_list(game, idgm, idlg, fam_game, bet_type, team, selected_index=0, play="0"):
    """Build the Derivatives array for the bet object from the game's line data."""
    raw_lines = _ensure_list(game.get("Derivatives", {}).get("line", []))
    result = []

    for line in raw_lines:
        try:
            idx = int(line.get("index", 0))
        except (TypeError, ValueError):
            continue

        d_num = idx + 5  # d1=index-4, d5=index0, d9=index4

        try:
            if bet_type == "spread":
                if team == "home":
                    points = float(line.get("hsprdt", 0))
                    odds = int(line.get("hsprdoddst", 0))
                else:
                    points = float(line.get("vsprdt", 0))
                    odds = int(line.get("vsprdoddst", 0))
            elif bet_type == "total":
                if team in ("over", "home"):
                    points = float(line.get("ovt", 0))
                    odds = int(line.get("ovoddst", 0))
                else:
                    points = float(line.get("unt", 0))
                    odds = int(line.get("unoddst", 0))
            else:  # moneyline (incl. 1X2 draw)
                points = 0.0
                if team == "draw":
                    raw_odds = line.get("drawoddst")
                elif team == "home":
                    raw_odds = line.get("hoddst")
                else:  # visitor / away
                    raw_odds = line.get("voddst")
                odds = int(raw_odds) if raw_odds is not None else 0
        except (TypeError, ValueError):
            continue

        # Derivatives PointsDisplay always uses + prefix (browser behaviour)
        f = float(points)
        iv = int(f)
        pval = iv if f == iv else f
        p_disp = f"+{pval}" if pval >= 0 else str(pval)  # always +
        p_desc = str(pval) if bet_type == "total" else p_disp  # Desc: no + for totals
        # OddsDisplay is integer (not string) — matches browser payload
        bet_id = f"{idgm}_{idlg}_{play}_{fam_game}_{idx}"

        # OddsDisplay: integer for negative odds, "+N" string for positive
        odds_display = f"+{odds}" if odds > 0 else odds

        result.append({
            "Index": idx,
            "OddsAmerican": odds,
            "OddsDisplay": odds_display,
            "Points": points,
            "PointsDisplay": p_disp,
            "BetId": bet_id,
            "Desc": f"{p_desc}   {odds}",
            "Id": f"d{d_num}_{idgm}_{idlg}_{play}_{fam_game}_{idx}",
            "Sel": idx == selected_index,
            "Show": True,
            "s_ml": line.get("s_ml", 0),
            "s_sp": line.get("s_sp", 1),
            "s_tot": line.get("s_tot", 1),
        })

    return result


def _format_points_display(points):
    """Format points value for display."""
    if points is None:
        return "0"
    try:
        f = float(points)
        i = int(f)
        val = f if f != i else i
        return f"+{val}" if val >= 0 else str(val)
    except Exception:
        return str(points)


def _build_bet_object(game, bet_to_place, matched_line=None, selected_index=0):
    """Build the Bet object for the Sports411 SendBets payload."""
    bet_type = (bet_to_place.get("type") or "spread").lower()
    team = normalize_team(bet_to_place.get("team") or "visitor")
    amount = float(bet_to_place.get("amount", 0))

    idgm = str(game.get("idgm", ""))
    idlg = str(game.get("idlg", "3"))
    fam_game = str(game.get("famGame", idgm))
    htm = game.get("htm", "")
    vtm = game.get("vtm", "")
    gmdt = game.get("gmdt", "")
    gmtm = game.get("gmtm", "")
    game_uuid = game.get("uuid", "").upper()
    parent_uuid = game.get("ParentUUID", game_uuid).upper()
    idgmtyp = str(game.get("idgmtyp", "133"))
    idspt = game.get("idspt", "NBA")
    gdesc = game.get("gdesc", "")  # e.g. "Game 3"

    sport_name = bet_to_place.get("sport_name", idspt).upper()
    meta = SPORT_META.get(sport_name, SPORT_META.get("NBA", {}))
    category_desc = meta.get("categoryDesc", "BASKETBALL")
    id_real_sport = meta.get("IdRealSport", 7)

    # Extract values from matched derivative line (or fall back to main line)
    if matched_line is not None:
        main_line = matched_line
        handicap, odds = extract_from_line(matched_line, bet_type, team)
    else:
        main_line, handicap, odds = extract_line_data(game, bet_type, team)
    odds_int = int(odds) if odds is not None else 0
    odds_str = f"+{odds_int}" if odds_int > 0 else str(odds_int)

    # Determine play value, team name and number
    play = _get_play_value(bet_type, team)

    if bet_type == "moneyline":
        handicap = 0.0
        if team == "draw":
            team_name = "Draw"
            team_number = 2
        elif team == "home":
            team_name = htm
            team_number = 0
        else:  # visitor
            team_name = vtm
            team_number = 1
    elif bet_type == "spread":
        if team == "home":
            team_name = htm
            team_number = 0
        else:
            team_name = vtm
            team_number = 1
    else:  # total — teamName is game description, not "home"/"over"
        team_name = f"{vtm} vs {htm}"
        team_number = 0

    handicap_val = float(handicap) if handicap is not None else 0.0
    h_str = _format_points_for_bet(handicap_val, bet_type)
    win_amount = calculate_win(amount, odds_int)

    bet_id = f"{idgm}_{idlg}_{play}_{fam_game}_{selected_index}"
    bet_guid = str(uuid_lib.uuid4())

    derivatives = _build_derivatives_list(game, idgm, idlg, fam_game, bet_type, team, selected_index, play=play)

    # Use gdesc ("Game 3") for game/series games, fall back to team matchup
    if gdesc:
        details = gdesc.lower()
        game_description = gdesc
    else:
        details = f"{vtm.lower()} vs {htm.lower()}"
        game_description = f"{vtm} vs {htm}"

    # pointsTeaser: no decimal for whole numbers, no + prefix
    points_teaser = str(int(handicap_val)) if handicap_val == int(handicap_val) else str(handicap_val)

    return {
        # Identity
        "posted": False,
        "guid": bet_guid,
        "betId": bet_id,
        "betType": 1,
        "type": "scheduleLine",
        "viewType": "mainGame",
        "lineStyle": "E",
        "lineType": bet_type,
        "wagerType": bet_type,
        "play": play,
        # Async — initially set for UseFreePlays (pre-submit state)
        "asyncPost": False,
        "asyncPostStatus": "1",
        "asyncGetBetStatus": "1",
        # Amounts — initially 0 for UseFreePlays, updated before SendBets
        "risk": 0,
        "riskPost": 0,
        "win": 0,
        "winPost": 0,
        # Odds / line
        "odds": odds_str,
        "oddsDisplay": odds_str,
        "oddsDisplayParlay": odds_str,
        "points": handicap_val,
        "pointsDisplay": h_str,
        "pointsDisplayParlay": h_str,
        "pointsTeaser": points_teaser,
        "initOdds": odds_int,
        "initPoints": handicap_val,
        "newOdds": "",
        "newPoints": 0,
        "oldOdds": "",
        "displayLine": f"{h_str}_{odds_str}",
        "oldDisplayLine": f"{h_str}_{odds_str}",
        # Team / selection
        "teamName": team_name,
        "teamNumber": team_number,
        "derivateIndex": selected_index,
        "Derivatives": derivatives,
        "DerivDesc": f"{h_str}   {odds_str}",
        "CombinationLimit": 0,
        "CombinationMult": 0,
        "CombinationPMult": 0,
        # Game identifiers
        "idCombinationGame": int(idgm),
        "idGame": int(idgm),
        "famIdg": int(fam_game),
        "parentIdg": int(fam_game),
        "parentUUID": parent_uuid,
        "uuid": game_uuid,
        "gmdt": gmdt,
        "gmtm": gmtm,
        "homeTeam": htm,
        "visitorTeam": vtm,
        "sport": idspt,
        "idlg": idlg,
        "categoryDesc": category_desc,
        "IdRealSport": id_real_sport,
        "gameType": "game",
        "gameTypeID": idgmtyp,
        "periodId": 0,
        # Game state
        "isGameLine": True,
        "isGameLive": game.get("LiveGame", False),
        "isGameOpen": True,
        "isFrozen": False,
        "isGameFreeze": False,
        "isMainFrozen": False,
        "isAsianHandicap": False,
        "isLineChange": False,
        "isLineChangeInMyFavor": False,
        # Descriptions
        "details": details,
        "gameDescription": game_description,
        "parentGameDescription": game_description,
        "parentHomeTeam": htm,
        "parentVisitorTeam": vtm,
        "leagueDesc": "GAME LINES",
        "hideForMaster": False,
        # Limits (filled in by GetMaxRiskAsync after this returns)
        "limitBase": 0,
        "limitMax": 0,
        "gamelimitBase": 0,
        "playerLimitBase": 0,
        # Freeze flags
        "spreadsLinesFreeze": main_line.get("s_sp", 1) if main_line else 1,
        "TotalsLinesFreeze": main_line.get("s_tot", 1) if main_line else 1,
        "moneyLinesFreeze": main_line.get("s_ml", 1) if main_line else 1,
        # Bet options
        "allowInPost": True,
        "allowhookups": str(game.get("allowhookups", "true")),
        "pitchers": "_",
        "selectedPitcher": 0,
        "postBetAmountType": "",
        "useFreePlays": False,
        "useFreePlaysPost": False,
        # SGP
        "sgp": False,
        "sgpCombinationId": "",
        "sgpIndex": 0,
        "sgpOdd": 0,
        "sgpSimulationVersion": 0,
        "sgpSpecifier": "",
        "supportsSGP": True,
        # Status / result
        "acceptedWithLineChange": False,
        "betReplaced": False,
        "processed": False,
        "success": False,
        "status": None,
        "ticketNumber": None,
        "eventId": 0,
        "gtmSel": 0,
        "indexStatus": 1,
        "valid": True,
        "errorMessage": "",
        "errorKey": "",
        "errorCombinationMsg": "",
        "errorCombinationMsgCode": 0,
    }


def _build_wager_payload(bet_obj, amount, win_amount, session_id, user_id, rt_qname):
    """Build the full SendBets request payload."""
    return {
        "o": {
            "BORequestData": {
                "BOParameters": {
                    "BORt": {},
                    "PrmWagerType": "1",
                    "UserId": user_id,
                    "RequestId": ""
                },
                "BOPost": {
                    "Bets": {
                        "rtQname": rt_qname,
                        "Bet": [bet_obj],
                        "Parlays": None,
                        "RequestId": "1",
                        "Teasers": None,
                        "activeAsyncPost": True,
                        "asyncPost": {
                            "notifMsgTimeMs": 60000,
                            "query": {"timeMs": 12000, "retries": 2}
                        },
                        "lineChangesSetting": 0,
                        "openSpotTotalRisk": 0,
                        "openSpotWagerGUID": "",
                        "postBetStatus": False,
                        "postBetTotalFreeplay": 0,
                        "postBetTotalRisk": amount,
                        "postBetTotalWin": win_amount,
                        "processed": False,
                        "valid": 0
                    }
                }
            }
        }
    }


def _build_use_free_plays_payload(bet_obj):
    """
    Build the UseFreePlays request payload.
    This is the "add to betslip" step — simpler wrapper than SendBets.
    Bet object should have asyncPost=false, risk=0, win=0, postBetAmountType="".
    """
    return {
        "o": {
            "BORequestData": {
                "BOParameters": {
                    "BORt": {},
                    "WagerType": "1"
                },
                "BOPost": {
                    "Bets": {
                        "Bet": [bet_obj]
                    }
                }
            }
        }
    }


# ═══════════════════════════════════════════════════════════════
#  PLACE BET
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False):
    """Place a bet on Sports411 via SendBets API."""
    import session  # read current driver

    print(f"🎯 Placing bet (attempt {attempt}/{max_attempts}) | Aggregator: {is_aggregator_bet}")

    bet_type = (bet_to_place.get("type") or "").lower()
    team = (bet_to_place.get("team") or "").lower()

    apply_action_gross_up(bet_to_place)
    amount = float(bet_to_place.get("amount", 0))
    sport_name = bet_to_place.get("sport_name", "NBA").upper()

    expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
    expected_handicap = bet_to_place.get("handicap")

    # Find the derivative line that matches the requested handicap+odds
    matched_line, matched_index = find_matching_line(
        game, bet_type, team, expected_handicap, expected_odds
    )
    if matched_index != 0:
        print(f"🎯 Matched derivative index={matched_index} for handicap={expected_handicap} odds={expected_odds}")
    else:
        print(f"📌 Using main line (index=0) — no derivative matched or none requested")

    actual_handicap, actual_odds = extract_from_line(matched_line, bet_type, team)

    expected_vs_actual = {
        "expected_odds": expected_odds,
        "actual_odds": actual_odds,
        "expected_handicap": expected_handicap,
        "actual_handicap": actual_handicap,
    }

    # ── Validate odds ──
    odds_acceptable = _are_odds_acceptable(expected_odds, actual_odds, is_aggregator_bet)
    handicap_match = True if expected_handicap is None else (
        abs(float(actual_handicap) - float(expected_handicap)) < 0.01
        if actual_handicap is not None else False
    )
    odds_changed = (
        expected_odds is not None
        and actual_odds is not None
        and int(expected_odds) != int(actual_odds)
    )

    if not odds_acceptable or not handicap_match:
        print(f"❌ Validation failed: Odds acceptable={odds_acceptable}, Handicap match={handicap_match}")
        return _fail(game, bet_to_place, "Odds/Handicap mismatch - bet not placed",
                     expected_vs_actual, start_time, is_aggregator_bet)

    # ── Build bet object using matched derivative line ──
    bet_obj = _build_bet_object(game, bet_to_place, matched_line=matched_line, selected_index=matched_index)
    win_amount = calculate_win(amount, actual_odds)

    # ── Get session info ──
    session_id = get_session_id(session.driver) if session.driver else ""
    user_id = session.extracted_user_id or USER_ID

    # ── Extract rtQname from the browser (website generates this, not us) ──
    rt_qname = None
    if session.driver:
        rt_qname = extract_rtqname(session.driver)
    if not rt_qname:
        # Fallback: construct one from session ID (same format the browser uses)
        betslip_uuid = str(uuid_lib.uuid4())
        rt_num = random.randint(100, 9999)
        rt_qname = f"BetSlipRTv4Topics_{session_id}_{betslip_uuid}_{rt_num}"
        print(f"⚠️ Using generated rtQname (fallback): {rt_qname}")

    print(f"💼 UserId: {user_id} | SessionId: {session_id[:8]}...")
    print(f"📦 Bet: {bet_type} {team} {format_odds(actual_odds)} ${amount}")
    print(f"📡 rtQname: {rt_qname}")

    gen_before_call = get_driver_generation()

    play = bet_obj.get("play", "0")

    # ── Step 1: GetMaxRiskAsync to get correct limitBase/limitMax ──
    limit_base = 0
    limit_max = 0
    try:
        max_risk_payload = {
            "o": {
                "BORequestData": {
                    "BOParameters": {
                        "BORt": {},
                        "TeaserBuyHalf": "false",
                        "TeaserWagerTypeId": "0",
                        "TeaserBuyOne": "false",
                        "IsFreePlay": False,
                        "Selections": [{
                            "GameId": int(game.get("idgm", 0)),
                            "Play": play,
                            "IsTnt": False,
                            "OddsAmerican": str(actual_odds),
                            "IsLive": bool(game.get("LiveGame", False))
                        }],
                        "WagerType": "0"
                    }
                }
            }
        }
        with lock:
            _, mr_resp, mr_dur = timed_call_api(
                session.driver, GETMAXRISK_URL, max_risk_payload,
                extra_headers={"rtqname": rt_qname}
            )
        mr_data = json.loads(mr_resp)
        games_limits = mr_data.get("Limits", {}).get("Games", [])
        if games_limits:
            limit = games_limits[0].get("Limit", 0)
            multiplier = games_limits[0].get("Multiplier", 1)
            limit_base = int(limit * multiplier)
            limit_max = int(limit_base * 1.1)
        print(f"📡 GetMaxRiskAsync in {mr_dur:.2f}s: limitBase={limit_base} limitMax={limit_max}")
    except Exception as e:
        print(f"⚠️ GetMaxRiskAsync failed (using 0): {e}")

    # Update bet object limits from GetMaxRiskAsync
    bet_obj["limitBase"] = limit_base
    bet_obj["limitMax"] = limit_max

    # ── Step 2: SetRt to register real-time channel ──
    game_uuid = game.get("uuid", game.get("ParentUUID", ""))
    idlg = str(game.get("idlg", "3"))
    set_rt_payload = {
        "o": {
            "BORequestData": {
                "BOParameters": {
                    "BORt": {},
                    "BoRt": {
                        "DeleteAll": False,
                        "OTopics": [
                            {"Mst": "GAME", "Rsi": "*", "Lid": idlg,  "Pgi": "*", "Gid": "*",                  "Pid": "*"},
                            {"Mst": "TNT",  "Rsi": "*", "Lid": idlg,  "Pgi": "*", "Gid": "*",                  "Pid": "*"},
                            {"Mst": "l",    "Rsi": "*", "Lid": idlg,  "Pgi": "*", "Gid": "*",                  "Pid": "*"},
                            {"Mst": "mrc",  "Rsi": "*", "Lid": idlg,  "Pgi": "*", "Gid": "*",                  "Pid": "*"},
                            {"Mst": "3",    "Rsi": "*", "Lid": idlg,  "Pgi": "*", "Gid": "*",                  "Pid": "*"},
                            {"Mst": "GAME", "Rsi": "*", "Lid": "*",   "Pgi": "*", "Gid": game_uuid.upper(),    "Pid": "*"},
                            {"Mst": "TNT",  "Rsi": "*", "Lid": "*",   "Pgi": "*", "Gid": game_uuid.upper(),    "Pid": "*"},
                            {"Mst": "mrc",  "Rsi": "*", "Lid": "*",   "Pgi": "*", "Gid": game_uuid.upper(),    "Pid": "*"},
                            {"Mst": "3",    "Rsi": "*", "Lid": "*",   "Pgi": "*", "Gid": game_uuid.upper(),    "Pid": "*"},
                        ]
                    }
                }
            }
        }
    }
    try:
        with lock:
            _, set_rt_resp, set_rt_dur = timed_call_api(
                session.driver, SETRT_URL, set_rt_payload,
                extra_headers={"rtqname": rt_qname}
            )
        print(f"📡 SetRt response in {set_rt_dur:.2f}s: {repr(set_rt_resp[:80])}")
    except Exception as e:
        print(f"⚠️ SetRt failed (continuing anyway): {e}")

    # ── Step 3: UseFreePlays — "add to betslip" (required before SendBets) ──
    # bet_obj is currently in pre-submit state (asyncPost=false, risk=0, win=0)
    try:
        ufp_payload = _build_use_free_plays_payload(bet_obj)
        with lock:
            _, ufp_resp, ufp_dur = timed_call_api(
                session.driver, USEFREEPLAYS_URL, ufp_payload,
                extra_headers={"rtqname": rt_qname}
            )
        print(f"📡 UseFreePlays response in {ufp_dur:.2f}s: {repr(str(ufp_resp)[:80])}")
    except Exception as e:
        print(f"⚠️ UseFreePlays failed (continuing anyway): {e}")

    # ── Step 4: Mutate bet_obj to submit state for SendBets ──
    bet_obj["asyncPost"] = True
    bet_obj["asyncPostStatus"] = "2"
    bet_obj["risk"] = amount
    bet_obj["win"] = win_amount
    bet_obj["postBetAmountType"] = "R"

    # Build the full SendBets payload (bet_obj is now in submit state)
    wager_payload = _build_wager_payload(bet_obj, amount, win_amount, session_id, user_id, rt_qname)

    try:
        with lock:
            _, raw_response, duration = timed_call_api(
                session.driver, WAGER_URL, wager_payload,
                extra_headers={"rtqname": rt_qname}
            )
        print(f"📡 SendBets response in {duration:.2f}s")
    except RuntimeError as e:
        err = str(e)
        print(f"❌ Wager API call failed: {err}")
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call,
                                      error_msg=f"Wager API error: {err}")
        return _fail(game, bet_to_place, f"Wager API error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    print(f"📨 Raw response ({len(raw_response)} chars): {repr(raw_response[:500])}")

    if not raw_response or not raw_response.strip():
        # asyncPost:true — server returns empty 200 immediately, result delivered via SignalR
        print("⚡ Empty 200 response (async bet submitted) — treating as accepted")
        result = {"success": True, "async": True, "attempts": attempt}
        time_taken = time.time() - start_time if start_time else None
        send_bet_success_notification(game, bet_to_place, {},
                                      expected_vs_actual if odds_changed else None,
                                      time_taken, is_aggregator_bet=is_aggregator_bet)
        return result

    try:
        parsed = json.loads(raw_response)
        print(f"📨 Response: {json.dumps(parsed)[:300]}")

        # ── Check for success: Wagers[0].Result == 1 and ErrorCode == 0 ──
        error_code = parsed.get("ErrorCode", -1)
        wagers = parsed.get("Wagers", [])

        if error_code == 0 and wagers and wagers[0].get("Result") == 1:
            print("✅ Bet placed successfully")
            result = {"success": True, "attempts": attempt, "response": parsed}
            time_taken = time.time() - start_time if start_time else None
            send_bet_success_notification(game, bet_to_place, parsed,
                                          expected_vs_actual if odds_changed else None,
                                          time_taken, is_aggregator_bet=is_aggregator_bet)
            return result

        # ── Wager rejected / error ──
        error_msg = parsed.get("ErrorMsg", "") or parsed.get("Message", "Unknown error")
        if not error_msg and wagers:
            wager_result = wagers[0]
            result_code = wager_result.get("Result", -1)
            error_msg = f"Wager result code: {result_code}"

        print(f"❌ Bet failed: ErrorCode={error_code} | {error_msg}")

        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call,
                                      error_msg=error_msg)

        error_result = {"success": False, "response": parsed, "error": error_msg}
        time_taken = time.time() - start_time if start_time else None
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
        return error_result

    except json.JSONDecodeError as e:
        print(f"❌ JSON parse error: {e}")
        print(f"❌ Raw response was: {repr(raw_response[:500])}")
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call,
                                      error_msg=f"JSON parse error: {e}")
        error_result = {"success": False, "raw": raw_response[:500] if raw_response else "", "error": str(e)}
        time_taken = time.time() - start_time if start_time else None
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
        return error_result

    except Exception as e:
        print(f"❌ Exception placing bet: {e}")

        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call,
                                      error_msg=str(e))

        error_result = {"success": False, "raw": raw_response[:200] if raw_response else "", "error": str(e)}
        time_taken = time.time() - start_time if start_time else None
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
        return error_result


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

def _are_odds_acceptable(expected, actual, is_aggregator):
    """Check if actual odds are acceptable vs expected."""
    if expected is None or actual is None:
        return expected is None
    exp_val, act_val = int(expected), int(actual)
    if exp_val == act_val:
        return True
    if is_aggregator:
        print(f"🔆 Aggregator bet: exact match required. Expected {format_odds(exp_val)} got {format_odds(act_val)} — REJECTED")
        return False
    if act_val >= exp_val:
        return True
    if odds_within_tolerance(act_val, exp_val, tolerance=3):
        print(f"⚡ Odds within 3-cent tolerance ({format_odds(exp_val)} → {format_odds(act_val)}) — accepting")
        return True
    return False


def _fail(game, bet_to_place, error_msg, expected_vs_actual=None,
          start_time=None, is_aggregator_bet=False, response=None):
    """Build a failure result and send notification."""
    error_result = {"success": False, "error": error_msg}
    if response:
        error_result["response"] = response
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
    return error_result


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet, failed_generation=None,
                       error_msg=""):
    """Relogin (or wait for another thread's relogin), refresh game, retry."""
    next_attempt = attempt + 1
    print(f"🔄 Relogin and retry (attempt {next_attempt}/{max_attempts})")

    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    odds_raw = bet_to_place.get("odds") or bet_to_place.get("oddds", "")
    htm = game.get("htm", "")
    vtm = game.get("vtm", "")

    try:
        send_telegram_message(
            f"🔄 <b>Bet Retry (S411)</b> — Attempt {next_attempt}/{max_attempts}\n"
            f"Game: {vtm} @ {htm}\n"
            f"Bet: {bet_type} {team} {format_odds(odds_raw)} ${amount}\n"
            f"❌ Error: {str(error_msg)[:200]}"
        )
    except Exception:
        pass

    relogin(failed_generation=failed_generation)
    time.sleep(1.5)
    live_games, _ = fetch_live_games(sport=sport_name)
    refreshed_game = live_games.get(str(game.get("idgm", "")))
    if refreshed_game:
        return place_bet(refreshed_game, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet)
    error_result = {"success": False, "error": "Game no longer available after relogin"}
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
    return error_result