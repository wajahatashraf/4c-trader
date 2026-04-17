# bet_placer.py
# ─────────────────────────────────────────────────────────────
# 2-step bet placement (SaveBet → confirmBet) + retry helpers
# ─────────────────────────────────────────────────────────────

import json
import time

from browser import timed_call_api
from config import SAVE_BET_URL, CONFIRM_BET_URL
from game_matcher import match_game_with_retry
from odds import normalize_team, extract_line_data, format_odds, odds_within_tolerance
from session import lock, relogin
from telegram import send_bet_success_notification, send_bet_failure_notification


# ═══════════════════════════════════════════════════════════════
#  PLACE BET  (2-step: SaveBet → confirmBet)
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False, retries_attempted=None):
    """
    Place a bet on Amapola:
      1. POST SaveBet  → get TicketNumber
      2. POST confirmBet → confirm with TicketNumber
    """
    import session

    print(f"🎯 Placing bet (attempt {attempt}/{max_attempts}) (Amapola) | Aggregator: {is_aggregator_bet}")

    bet_type = bet_to_place.get("type")
    team = normalize_team(bet_to_place.get("team"))
    sport_name = bet_to_place.get("sport_name", "").upper()

    expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
    if isinstance(expected_odds, str):
        try:
            expected_odds = int(expected_odds)
        except ValueError:
            pass
    expected_handicap = bet_to_place.get("handicap")

    wager_id, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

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
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    if not wager_id:
        return _fail(game, bet_to_place, f"No wager ID found for {bet_type}/{team}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    # ─────────────────────────────────────────────────────────
    #  STEP 1: SaveBet
    # ─────────────────────────────────────────────────────────
    save_bet_payload = {
        "CaptchaMessage": None,
        "DelayKey": "",
        "DelaySeconds": 0,
        "Details": [{
            "BetType": "S",
            "TotalPicks": 1,
            "IdTeaser": 0,
            "IsFreePlay": False,
            "Amount": bet_to_place["amount"],
            "RoundRobinOptions": [],
            "AmountCalculation": "R",
            "ContinueOnPush": True,
            "PropParlay": False,
            "Wagers": [{"Id": wager_id, "PitcherVisitor": False, "PitcherHome": False}],
        }],
        "PasswordConfirmation": None,
    }

    print(f"📦 SaveBet wager ID: {wager_id}")
    print(f"📦 SaveBet amount: ${bet_to_place['amount']}")

    try:
        with lock:
            _, raw_response, _ = timed_call_api(
                session.driver, session.current_token, SAVE_BET_URL, save_bet_payload
            )
    except RuntimeError as e:
        err = str(e)
        print(f"❌ SaveBet API failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted)
        return _fail(game, bet_to_place, f"SaveBet error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    try:
        if not raw_response or not raw_response.strip():
            print("❌ SaveBet returned empty response")
            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted)
            return _fail(game, bet_to_place, "SaveBet returned empty response",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted)

        save_response = json.loads(raw_response)
        print(f"📋 SaveBet response: {json.dumps(save_response)[:500]}")

        # ── Check SaveBet errors ──
        bets = save_response.get("Bets", [])
        if bets:
            errors = bets[0].get("Errors", {})
            bet_errs = errors.get("Bet", [])
            item_errs = errors.get("Items", [])
            line_changes = errors.get("LineChanges", [])

            if bet_errs or item_errs:
                all_errors = bet_errs + item_errs
                error_msg = "; ".join(str(e) for e in all_errors)
                print(f"❌ SaveBet errors: {error_msg}")
                return _fail(game, bet_to_place, error_msg, expected_vs_actual, start_time,
                             is_aggregator_bet, retries_attempted=retries_attempted)

            if line_changes:
                print(f"⚠️ Line changed: {line_changes}")
                if attempt < max_attempts:
                    time.sleep(0.5)
                    refreshed = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
                    if refreshed:
                        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
                return _fail(game, bet_to_place, f"Line changed: {line_changes}",
                             expected_vs_actual, start_time, is_aggregator_bet,
                             retries_attempted=retries_attempted)

        # ── Get TicketNumber (with DelayKey retries) ──
        ticket_number, save_response = _get_ticket_number(save_response, save_bet_payload, session)
        if not ticket_number:
            return _fail(game, bet_to_place, "No TicketNumber returned after retries",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         response=save_response, retries_attempted=retries_attempted)

        final_delay = save_response.get("DelaySeconds", 0)
        if final_delay > 0:
            print(f"⏳ Final delay: {final_delay}s")
            time.sleep(final_delay)

        print(f"🎫 TicketNumber: {ticket_number}")

        # ─────────────────────────────────────────────────────
        #  STEP 2: confirmBet
        # ─────────────────────────────────────────────────────
        confirm_payload = {"TicketNumber": ticket_number}

        with lock:
            _, confirm_raw, _ = timed_call_api(
                session.driver, session.current_token, CONFIRM_BET_URL, confirm_payload
            )

        confirm_response = json.loads(confirm_raw)
        print(f"📋 confirmBet response: {json.dumps(confirm_response)[:500]}")

        confirm_errors = confirm_response.get("Errors", confirm_response.get("errors", []))
        if confirm_errors:
            return _fail(game, bet_to_place, f"confirmBet errors: {confirm_errors}",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         response=confirm_response, retries_attempted=retries_attempted)

        # ── SUCCESS ──
        print(f"✅ Bet placed and confirmed! Ticket: {ticket_number}")
        result = {
            "success": True,
            "attempts": attempt,
            "ticket_number": ticket_number,
            "save_response": save_response,
            "confirm_response": confirm_response,
        }
        time_taken = time.time() - start_time if start_time else None
        send_bet_success_notification(
            game, bet_to_place, save_response,
            expected_vs_actual if odds_changed else None,
            time_taken, is_aggregator_bet=is_aggregator_bet,
            retries_attempted=retries_attempted,
        )
        return result

    except Exception as e:
        print(f"❌ Exception placing bet: {e}")
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted)
        return _fail(game, bet_to_place, str(e), expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

def _are_odds_acceptable(expected, actual, is_aggregator):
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
        print(f"⚡ Odds within tolerance ({format_odds(exp_val)} → {format_odds(act_val)})")
        return True
    return False


def _fail(game, bet_to_place, error_msg, expected_vs_actual=None,
          start_time=None, is_aggregator_bet=False, response=None, retries_attempted=None):
    error_result = {"success": False, "error": error_msg}
    if response:
        error_result["response"] = response
    time_taken = time.time() - start_time if start_time else None
    send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                  retries_attempted=retries_attempted)
    return error_result


def _refresh_and_match(game, bet_to_place, is_aggregator_bet):
    """Re-fetch live games and run match_game_with_retry. Returns matched game or None."""
    payload = {
        "match_id": game.get("GameNum"),
        "bet_to_place": bet_to_place,
        "is_aggregator_bet": is_aggregator_bet,
    }
    matched, _, _ = match_game_with_retry(payload, max_retries=1)
    return matched


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet, retries_attempted=None):
    print(f"🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    relogin()
    time.sleep(1.5)
    refreshed = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
    return _fail(game, bet_to_place, "Game not found after relogin",
                 start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                 retries_attempted=retries_attempted)


def _get_ticket_number(save_response, save_bet_payload, session):
    """Extract TicketNumber, retrying with DelayKey if needed."""
    ticket = save_response.get("TicketNumber")
    delay_seconds = save_response.get("DelaySeconds", 0)
    delay_key = save_response.get("DelayKey", "")

    if ticket or not delay_key:
        return ticket, save_response

    print("⏳ No TicketNumber yet — got DelayKey, will retry with delay")
    for delay_attempt in range(1, 4):
        if delay_seconds > 0:
            print(f"⏳ Waiting {delay_seconds}s before retry {delay_attempt}/3...")
            time.sleep(delay_seconds)

        save_bet_payload["DelayKey"] = delay_key
        save_bet_payload["DelaySeconds"] = delay_seconds
        print(f"🔄 SaveBet retry {delay_attempt}/3 with DelayKey")

        try:
            with lock:
                _, retry_raw, _ = timed_call_api(
                    session.driver, session.current_token, SAVE_BET_URL, save_bet_payload
                )
            save_response = json.loads(retry_raw)
            print(f"📋 SaveBet retry {delay_attempt} response: {json.dumps(save_response)[:500]}")

            ticket = save_response.get("TicketNumber")
            delay_seconds = save_response.get("DelaySeconds", 0)
            delay_key = save_response.get("DelayKey", delay_key)

            if ticket:
                print(f"✅ Got TicketNumber on delay retry {delay_attempt}")
                return ticket, save_response
            print(f"⚠️ Still no TicketNumber on delay retry {delay_attempt}")

        except Exception as err:
            print(f"❌ SaveBet delay retry {delay_attempt} failed: {err}")
            break

    return None, save_response