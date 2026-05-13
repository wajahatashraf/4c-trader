# bet_placer.py
# ─────────────────────────────────────────────────────────────
# Bet placement (ProcessWagers) + retry helpers
# ─────────────────────────────────────────────────────────────

import json
import re
import time

from browser import timed_call_api
from config import WAGER_URL, PASSWORD
from game_matcher import fetch_live_games
from odds import format_odds, odds_within_tolerance, extract_line_data
from session import lock, relogin, get_driver_generation
from telegram import (
    send_telegram_message,
    send_failed_bet_message,
    send_bet_success_notification,
    send_bet_failure_notification,
)


# ═══════════════════════════════════════════════════════════════
#  PLACE BET
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=2,
              start_time=None, is_aggregator_bet=False):
    """Place a bet on BetWar via ProcessWagers API."""
    import session  # read current driver/token

    print(f"🎯 Placing bet (attempt {attempt}/{max_attempts}) | Aggregator: {is_aggregator_bet}")

    sides = game["sides"]
    visitor = min(sides, key=lambda x: int(x["rotation"]))
    home = max(sides, key=lambda x: int(x["rotation"]))

    bet_type = bet_to_place.get("type")
    team = bet_to_place.get("team")

    sport_name = bet_to_place.get("sport_name")
    if sport_name:
        sport_name = sport_name.upper()

    expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
    expected_handicap = bet_to_place.get("handicap")

    # Get actual values via extract_line_data
    bet_data, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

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

    if not bet_data or not bet_data.get("key"):
        return _fail(game, bet_to_place, f"Invalid bet data for {bet_type}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    # ── Build wager payload ──
    selection = {
        "text": "",
        "data": bet_data["key"],
        "amount": str(bet_to_place["amount"]),
        "line": bet_data.get("line"),
        "lineid": "0",
        "isfreeplay": False,
        "isopenparlay": False,
        "target": bet_data.get("target", 2),
        "sporttype": game["sporttype"],
        "odds": bet_data.get("odds"),
        "amounttype": 0,
        "idsport": game["idsport"],
        "opensidestatus": 2
    }

    wager_payload = {
        "selections": json.dumps([selection]),
        "token": session.current_token,
        "wagertype": "1",
        "wageramount": 0,
        "openspots": 0,
        "rrcombinations": "",
        "wagerid": 0,
        "idTeaser": 0,
        "amountType": 0,
        "ifbettype": 0,
        "password": PASSWORD
    }

    print(f"🔑 Token being sent: {repr(session.current_token[:30]) if session.current_token else 'None'}...")
    print(f"📦 Full processWagerInfo: {json.dumps(wager_payload)[:300]}")

    # ── Capture driver generation BEFORE the API call ──
    # If the call fails and we need to relogin, we pass this generation
    # so that only ONE thread actually relogins — others just wait.
    gen_before_call = get_driver_generation()

    try:
        with lock:
            _, raw_response, _ = timed_call_api(
                session.driver, WAGER_URL, {"processWagerInfo": json.dumps(wager_payload)}
            )
    except RuntimeError as e:
        err = str(e)
        print(f"❌ Wager API call failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call)
        return _fail(game, bet_to_place, f"Wager API error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet)

    try:
        parsed = json.loads(json.loads(raw_response).get("d", "{}"))

        # ── SUCCESS: balance field with available/pending ──
        balance_raw = parsed.get("balance")
        if balance_raw:
            try:
                balance_data = json.loads(balance_raw) if isinstance(balance_raw, str) else balance_raw
            except Exception:
                balance_data = {}
            if "available" in balance_data or "pending" in balance_data:
                print("✅ Bet placed successfully")
                result = {"success": True, "attempts": attempt, "response": parsed}
                time_taken = time.time() - start_time if start_time else None
                send_bet_success_notification(game, bet_to_place, parsed,
                                              expected_vs_actual if odds_changed else None,
                                              time_taken, is_aggregator_bet=is_aggregator_bet)
                return result

        # ── WAGER LIMIT or MINIMUM AMOUNT: inspect content list ──
        content_raw = parsed.get("content", "")
        try:
            content_list = json.loads(content_raw) if isinstance(content_raw, str) else content_raw
        except Exception:
            content_list = []
        if isinstance(content_list, list) and content_list and isinstance(content_list[0], dict):
            first = content_list[0]
            if "message" in first:
                limit_message = first["message"]
                print("⚠️ Wager limit: " + str(limit_message))

                # Betwar uses a few formats for limit messages:
                #   "$3000 max bet"            (dollar-sign prefix)
                #   "Limit = 1000 until ..."   (no $; "Limit = N")
                #   "Limit: 500"               (colon-separated)
                # Match any of them.
                wager_limit_match = re.search(
                    r'(?:\$|Limit\s*[:=]\s*)(\d+(?:\.\d+)?)',
                    limit_message,
                    re.IGNORECASE,
                )
                original_amount = bet_to_place.get("amount", 0)

                if wager_limit_match and attempt < max_attempts:
                    wager_limit = float(wager_limit_match.group(1))
                    # Retry at the exact limit (Betwar's stated max, not a buffered amount).
                    reduced_amount = wager_limit
                    print(f"💡 Wager limit is ${wager_limit:.0f} — retrying with ${reduced_amount:.2f}")

                    # Notify the chat that we hit the limit and are retrying smaller.
                    matchup = (
                        f"{game.get('sides', [{}])[0].get('name', '?')} @ "
                        f"{game.get('sides', [{}])[1].get('name', '?')}"
                        if len(game.get("sides", [])) >= 2 else "?"
                    )
                    try:
                        send_telegram_message(
                            f"⚠️ <b>Wager limit hit (Betwar)</b>\n"
                            f"Match ID: {game.get('matchId', 'unknown')}\n"
                            f"Game: {matchup}\n"
                            f"Limit: ${wager_limit:.0f}\n"
                            f"Original: ${float(original_amount):.0f}\n"
                            f"Retrying with: ${reduced_amount:.0f}"
                        )
                    except Exception as e:
                        print(f"⚠️ Failed to send wager-limit Telegram: {e}")

                    reduced_bet = dict(bet_to_place)
                    reduced_bet["amount"] = reduced_amount
                    reduced_bet["_wager_limit"] = wager_limit

                    live_games = fetch_live_games(sport=sport_name)
                    refreshed_game = live_games.get(game["matchId"])
                    if refreshed_game:
                        return place_bet(refreshed_game, reduced_bet, attempt + 1, max_attempts,
                                         start_time, is_aggregator_bet)
                    else:
                        return _fail(game, bet_to_place,
                                     "Game no longer available after wager limit retry",
                                     expected_vs_actual, start_time, is_aggregator_bet,
                                     response=parsed)

                return _fail(game, bet_to_place, limit_message,
                             expected_vs_actual, start_time, is_aggregator_bet,
                             response=parsed)

            if "amount" in first:
                try:
                    min_amount = int(float(first["amount"]))
                except Exception:
                    min_amount = first["amount"]
                print("⚠️ Minimum bet amount: " + str(min_amount))
                return _fail(game, bet_to_place, f"Minimum bet amount is {min_amount}",
                             expected_vs_actual, start_time, is_aggregator_bet,
                             response=parsed)

        # ── Token expired (messagetype 7) ──
        if parsed.get("messagetype") == 7:
            print("⚠️ Token expired")
            print(f"🔍 Full response: {raw_response[:500]}")
            print(f"🔑 Token used: {repr(session.current_token[:50]) if session.current_token else 'None'}")

            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, gen_before_call)

            # After max attempts, send special token expire notification
            time_taken = time.time() - start_time if start_time else None
            if not is_aggregator_bet:
                from telegram import _format_bet_description
                bet_type_str, bet_info, matchup, match_id = _format_bet_description(game, bet_to_place)
                message = f"❌ <b>BET FAILED - MISMATCH (Betwar)</b>\n"
                message += f"Match ID: {match_id}\n"
                message += f"Game: {matchup}\n"
                message += f"Bet Type: {bet_type_str}\n"
                message += f"Bet: {bet_info}\n"
                message += f"⏱️ Time: {time_taken:.2f}s\n"
                message += f"Token expire"

                try:
                    if float(bet_to_place.get("amount", 0)) > 500:
                        send_failed_bet_message(message)
                    else:
                        send_telegram_message(message)
                except (ValueError, TypeError):
                    send_telegram_message(message)

            return {"success": False, "error": "Token expired after retries"}

        # ── Any other error — retry with relogin and game rematch ──
        print(f"❌ Bet failed: {parsed.get('message', 'Unknown error')}")

        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call)

        error_result = {"success": False, "response": parsed}
        time_taken = time.time() - start_time if start_time else None
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
        return error_result

    except Exception as e:
        print(f"❌ Exception placing bet: {e}")

        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, gen_before_call)

        error_result = {"success": False, "raw": locals().get("raw_response", ""), "error": str(e)}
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
                       start_time, is_aggregator_bet, failed_generation=None):
    """Relogin (or wait for another thread's relogin), refresh game, retry."""
    print(f"🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    relogin(failed_generation=failed_generation)
    time.sleep(1.5)
    live_games = fetch_live_games(sport=sport_name)
    refreshed_game = live_games.get(game["matchId"])
    if refreshed_game:
        return place_bet(refreshed_game, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet)
    error_result = {"success": False, "error": "Game no longer available after relogin"}
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet)
    return error_result