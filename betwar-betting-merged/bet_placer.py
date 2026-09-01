# bet_placer.py
# ─────────────────────────────────────────────────────────────
# 3-step bet placement (AddBet → SaveBet → confirmBet) + retry helpers
# ─────────────────────────────────────────────────────────────

import json
import time

import report_log
from browser import timed_call_api
from config import ADD_BET_URL, SAVE_BET_URL, CONFIRM_BET_URL
from game_matcher import fetch_live_games, match_game_with_retry
from odds import *
from session import lock, relogin
from telegram import *


# ── Retry tuning for the server's "Hitting game too fast" / "Game is not
# available" responses (a per-game rate limit on the book side) ──
_MAX_FETCH_RETRIES = 8          # max place_bet attempts when a rematch+retry is needed
_REMATCH_WAIT_S = 0.5           # spacing before a rematch+retry after a busy-game error
_RESUBMIT_SPACING_S = 0.6       # spacing before re-adding an accepted SaveBet line change,
                                # so the back-to-back SaveBet doesn't trip the rate limit


# ═══════════════════════════════════════════════════════════════
#  PLACE BET  (2-step: SaveBet → confirmBet)
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False, retries_attempted=None,
              suppress_notifications=False, in_limit_retry=False):
    """
    Place a bet on Betwar:
      1. POST AddBet   → register wager in the slip
      2. POST SaveBet  → get TicketNumber
      3. POST confirmBet → confirm with TicketNumber
    """
    import session  # read current driver/token

    print(f"🎯 Placing bet (attempt {attempt}/{max_attempts}) (Betwar) | Aggregator: {is_aggregator_bet}")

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

    # Fallback to base line for reporting if no line matched
    if wager_id is None:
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
                     expected_vs_actual, start_time, is_aggregator_bet,retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    if not wager_id:
        return _fail(game, bet_to_place, f"No wager ID found for {bet_type}/{team}",
                     expected_vs_actual, start_time, is_aggregator_bet,retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    # ── Build bet detail (shared by AddBet and SaveBet) ──
    bet_detail = {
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
    }

    print(f"📦 Wager ID: {wager_id}")
    print(f"📦 Amount: ${bet_to_place['amount']}")

    # ─────────────────────────────────────────────────────────
    #  STEP 1: AddBet — register wager in the bet slip
    # ─────────────────────────────────────────────────────────
    add_bet_payload = [bet_detail]

    try:
        with lock:
            _, add_raw, add_dur = timed_call_api(session.driver, session.current_token,
                                                  ADD_BET_URL, add_bet_payload)
    except RuntimeError as e:
        err = str(e)
        print(f"❌ AddBet API failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"AddBet API: {err}", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
        return _fail(game, bet_to_place, f"AddBet error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    try:
        if not add_raw or not add_raw.strip():
            print("❌ AddBet returned empty response")
            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger="AddBet empty response", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
            return _fail(game, bet_to_place, "AddBet returned empty response",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

        add_response = json.loads(add_raw)
        print(f"📋 AddBet response ({add_dur:.2f}s): {json.dumps(add_response)[:500]}")

        # Check AddBet for errors / line changes
        add_bets = add_response.get("Bets", [])
        if add_bets:
            add_errors = add_bets[0].get("Errors", {})
            add_bet_errs = add_errors.get("Bet", [])
            add_item_errs = add_errors.get("Items", [])
            add_line_changes = add_errors.get("LineChanges", [])

            if add_bet_errs or add_item_errs:
                all_add_errors = add_bet_errs + add_item_errs
                add_err_msg = "; ".join(str(e) for e in all_add_errors)
                print(f"❌ AddBet errors: {add_err_msg}")

                # Max-wager / account cap ("Exceeds your account setting limit"
                # or "Your maximum wager is X …") → retry at the cap, then 50%, then 25%.
                # Never from inside a limit retry — the outer cascade owns the
                # step-down, and re-entering here recurses without bound.
                if not in_limit_retry and errors_contain_max_wager_limit(all_add_errors):
                    result = _handle_max_wager_limit_retry(
                        all_add_errors, game, bet_to_place, expected_vs_actual,
                        start_time, is_aggregator_bet, retries_attempted=retries_attempted
                    )
                    if result is not None:
                        return result

                # "Game is not available" or "Hitting game too fast" → rematch + retry (up to 8)
                busy_result = _retry_on_busy_game(
                    all_add_errors, f"AddBet error: {add_err_msg}", game, bet_to_place,
                    expected_vs_actual, attempt, start_time, is_aggregator_bet,
                    retries_attempted, where="AddBet", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                if busy_result is not None:
                    return busy_result

                return _fail(game, bet_to_place, f"AddBet error: {add_err_msg}",
                             expected_vs_actual, start_time, is_aggregator_bet,
                             retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

            # If line changed, validate new odds before updating wager ID for SaveBet
            if add_line_changes:
                print(f"⚠️ AddBet line change: {add_line_changes}")
                for lc in add_line_changes:
                    new_id = lc.get("Id")
                    if new_id:
                        new_line_odds = _extract_odds_from_wager_id(new_id)
                        new_line_hcap = _extract_handicap_from_wager_id(new_id)
                        print(f"    → New ID: {new_id} | Parsed odds: {format_odds(new_line_odds)} | Parsed handicap: {new_line_hcap}")

                        new_odds_ok = _are_odds_acceptable(expected_odds, new_line_odds, is_aggregator_bet)
                        new_hcap_ok = True if expected_handicap is None else (
                            abs(float(new_line_hcap) - float(expected_handicap)) < 0.01
                            if new_line_hcap is not None else False
                        )

                        if new_odds_ok and new_hcap_ok:
                            wager_id = new_id
                            bet_detail["Wagers"][0]["Id"] = new_id
                            if new_line_odds is not None:
                                actual_odds = new_line_odds
                                expected_vs_actual["actual_odds"] = new_line_odds
                            if new_line_hcap is not None:
                                expected_vs_actual["actual_handicap"] = new_line_hcap
                            print(f"    ✅ AddBet line change accepted — proceeding with new ID")
                        else:
                            reason = []
                            if not new_odds_ok:
                                reason.append(f"odds {format_odds(expected_odds)} → {format_odds(new_line_odds)} not acceptable")
                            if not new_hcap_ok:
                                reason.append(f"handicap {expected_handicap} → {new_line_hcap} mismatch")
                            print(f"    ❌ AddBet line change rejected: {', '.join(reason)}")
                            return _fail(game, bet_to_place, f"AddBet line changed, {', '.join(reason)}",
                                         expected_vs_actual, start_time, is_aggregator_bet,
                                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    except Exception as e:
        print(f"❌ AddBet response parse error: {e}")
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"AddBet parse error: {e}", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
        return _fail(game, bet_to_place, f"AddBet parse error: {e}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    # ─────────────────────────────────────────────────────────
    #  STEP 2: SaveBet
    # ─────────────────────────────────────────────────────────
    save_bet_payload = {
        "CaptchaMessage": None,
        "DelayKey": "",
        "DelaySeconds": 0,
        "Details": [bet_detail],
        "PasswordConfirmation": None,
    }

    try:
        with lock:
            _, raw_response, _ = timed_call_api(session.driver, session.current_token,
                                                SAVE_BET_URL, save_bet_payload)
    except RuntimeError as e:
        err = str(e)
        print(f"❌ SaveBet API failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"SaveBet API: {err}", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
        return _fail(game, bet_to_place, f"SaveBet error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

    try:
        # Handle empty response
        if not raw_response or not raw_response.strip():
            print("❌ SaveBet returned empty response")
            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger="SaveBet empty response", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
            return _fail(game, bet_to_place, "SaveBet returned empty response",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

        save_response = json.loads(raw_response)
        print(f"📋 SaveBet response: {json.dumps(save_response)[:500]}")

        # ── Top-level minimum wager error ──
        top_desc = save_response.get("Description", "") or save_response.get("description", "")
        if top_desc and "minimum wager" in top_desc.lower():
            result = _handle_min_wager_retry([save_response], game, bet_to_place, attempt,
                                             max_attempts, start_time, is_aggregator_bet,
                                             retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
            if result is not None:
                return result

        # ── Top-level max-wager / account cap error ──
        if top_desc and not in_limit_retry and is_max_wager_limit_error(top_desc):
            result = _handle_max_wager_limit_retry(
                [save_response], game, bet_to_place, expected_vs_actual,
                start_time, is_aggregator_bet, retries_attempted=retries_attempted
            )
            if result is not None:
                return result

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

                # Min wager retry
                result = _handle_min_wager_retry(all_errors, game, bet_to_place, attempt,
                                                 max_attempts, start_time, is_aggregator_bet,
                                                 retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                if result is not None:
                    return result

                # Max wager limit retry (never from inside a limit retry — see above)
                if not in_limit_retry and errors_contain_max_wager_limit(all_errors):
                    result = _handle_max_wager_limit_retry(
                        all_errors, game, bet_to_place, expected_vs_actual,
                        start_time, is_aggregator_bet, retries_attempted=retries_attempted
                    )
                    if result is not None:
                        return result

                # "Hitting game too fast" or "Game is not available" → full rematch + retry, max 8 tries
                busy_result = _retry_on_busy_game(
                    all_errors, error_msg, game, bet_to_place, expected_vs_actual,
                    attempt, start_time, is_aggregator_bet, retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                if busy_result is not None:
                    return busy_result

                # Generic error
                error_result = {"success": False, "error": error_msg, "response": save_response}
                time_taken = time.time() - start_time if start_time else None
                if not suppress_notifications:
                    send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                                  time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                                  retries_attempted=retries_attempted)
                return error_result

            # Line changes — check if new line is acceptable, then re-do AddBet → SaveBet
            if line_changes:
                print(f"⚠️ Line changed: {line_changes}")
                new_id = line_changes[0].get("Id") if line_changes else None

                if new_id:
                    new_line_odds = _extract_odds_from_wager_id(new_id)
                    new_line_handicap = _extract_handicap_from_wager_id(new_id)

                    print(f"    → New ID: {new_id} | Parsed odds: {format_odds(new_line_odds)} | Parsed handicap: {new_line_handicap}")

                    # Check if the new line is acceptable
                    new_odds_ok = _are_odds_acceptable(expected_odds, new_line_odds, is_aggregator_bet)
                    new_hcap_ok = True if expected_handicap is None else (
                        abs(float(new_line_handicap) - float(expected_handicap)) < 0.01
                        if new_line_handicap is not None else False
                    )

                    if new_odds_ok and new_hcap_ok:
                        print(f"    ✅ New line acceptable (odds {format_odds(expected_odds)} → {format_odds(new_line_odds)}) — re-doing AddBet → SaveBet with new ID")

                        # Update wager ID for the full AddBet → SaveBet retry
                        wager_id = new_id
                        bet_detail["Wagers"][0]["Id"] = new_id

                        # Update expected_vs_actual for notifications
                        if new_line_odds is not None:
                            expected_vs_actual["actual_odds"] = new_line_odds
                            odds_changed = (expected_odds is not None and int(expected_odds) != int(new_line_odds))
                        if new_line_handicap is not None:
                            expected_vs_actual["actual_handicap"] = new_line_handicap

                        # The book just moved the line on SaveBet; firing AddBet→SaveBet
                        # again immediately trips the per-game "Hitting game too fast"
                        # rate limit (observed SaveBet→SaveBet gaps ~0.4s fail 100% of the
                        # time). Space the re-submit so the second SaveBet lands ~0.9s out.
                        time.sleep(_RESUBMIT_SPACING_S)

                        # ── Re-do STEP 1: AddBet with new ID ──
                        try:
                            re_add_payload = [bet_detail]
                            with lock:
                                _, re_add_raw, re_add_dur = timed_call_api(
                                    session.driver, session.current_token,
                                    ADD_BET_URL, re_add_payload)
                            re_add_response = json.loads(re_add_raw)
                            print(f"📋 AddBet re-submit response ({re_add_dur:.2f}s): {json.dumps(re_add_response)[:500]}")

                            # Check AddBet re-submit for errors
                            re_add_bets = re_add_response.get("Bets", [])
                            if re_add_bets:
                                re_add_errs = re_add_bets[0].get("Errors", {})
                                re_add_bet_errs = re_add_errs.get("Bet", [])
                                re_add_item_errs = re_add_errs.get("Items", [])
                                re_add_line_changes = re_add_errs.get("LineChanges", [])

                                if re_add_bet_errs or re_add_item_errs:
                                    all_re_add_errors = re_add_bet_errs + re_add_item_errs
                                    re_add_err_msg = "; ".join(str(e) for e in all_re_add_errors)
                                    print(f"❌ AddBet re-submit errors: {re_add_err_msg}")
                                    busy_result = _retry_on_busy_game(
                                        all_re_add_errors, f"AddBet re-submit error: {re_add_err_msg}",
                                        game, bet_to_place, expected_vs_actual, attempt, start_time,
                                        is_aggregator_bet, retries_attempted, where="AddBet re-submit", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                                    if busy_result is not None:
                                        return busy_result
                                    return _fail(game, bet_to_place, f"AddBet re-submit error: {re_add_err_msg}",
                                                 expected_vs_actual, start_time, is_aggregator_bet,
                                                 retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

                                # If AddBet re-submit also has line changes, update ID again
                                if re_add_line_changes:
                                    print(f"⚠️ AddBet re-submit line change: {re_add_line_changes}")
                                    for lc2 in re_add_line_changes:
                                        lc2_id = lc2.get("Id")
                                        if lc2_id:
                                            lc2_odds = _extract_odds_from_wager_id(lc2_id)
                                            lc2_hcap = _extract_handicap_from_wager_id(lc2_id)
                                            lc2_odds_ok = _are_odds_acceptable(expected_odds, lc2_odds, is_aggregator_bet)
                                            lc2_hcap_ok = True if expected_handicap is None else (
                                                abs(float(lc2_hcap) - float(expected_handicap)) < 0.01
                                                if lc2_hcap is not None else False
                                            )
                                            if lc2_odds_ok and lc2_hcap_ok:
                                                wager_id = lc2_id
                                                bet_detail["Wagers"][0]["Id"] = lc2_id
                                                if lc2_odds is not None:
                                                    expected_vs_actual["actual_odds"] = lc2_odds
                                                print(f"    ✅ AddBet re-submit line change accepted: {lc2_id}")
                                            else:
                                                print(f"    ❌ AddBet re-submit line change rejected — too many shifts")
                                                return _fail(game, bet_to_place,
                                                             f"Line changed multiple times, final odds not acceptable",
                                                             expected_vs_actual, start_time, is_aggregator_bet,
                                                             retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

                        except RuntimeError as e:
                            err = str(e)
                            print(f"❌ AddBet re-submit API failed: {err}")
                            if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
                                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                            return _fail(game, bet_to_place, f"AddBet re-submit error: {err}",
                                         expected_vs_actual, start_time, is_aggregator_bet,
                                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)
                        except Exception as e:
                            print(f"❌ AddBet re-submit parse error: {e}")
                            return _fail(game, bet_to_place, f"AddBet re-submit parse error: {e}",
                                         expected_vs_actual, start_time, is_aggregator_bet,
                                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

                        # ── Re-do STEP 2: SaveBet with new ID ──
                        save_bet_payload["Details"] = [bet_detail]
                        try:
                            with lock:
                                _, raw_response2, _ = timed_call_api(
                                    session.driver, session.current_token,
                                    SAVE_BET_URL, save_bet_payload)
                            save_response = json.loads(raw_response2)
                            print(f"📋 SaveBet re-submit response: {json.dumps(save_response)[:500]}")

                            # Check for errors on re-submit
                            rebets = save_response.get("Bets", [])
                            if rebets:
                                re_errs = rebets[0].get("Errors", {})
                                re_bet_errs = re_errs.get("Bet", [])
                                re_item_errs = re_errs.get("Items", [])
                                re_line_changes = re_errs.get("LineChanges", [])

                                if re_bet_errs or re_item_errs:
                                    all_re_errors = re_bet_errs + re_item_errs
                                    re_err_msg = "; ".join(str(e) for e in all_re_errors)
                                    print(f"❌ SaveBet re-submit errors: {re_err_msg}")
                                    busy_result = _retry_on_busy_game(
                                        all_re_errors, f"SaveBet re-submit error: {re_err_msg}",
                                        game, bet_to_place, expected_vs_actual, attempt, start_time,
                                        is_aggregator_bet, retries_attempted, where="SaveBet re-submit", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                                    if busy_result is not None:
                                        return busy_result
                                    return _fail(game, bet_to_place, f"SaveBet re-submit error: {re_err_msg}",
                                                 expected_vs_actual, start_time, is_aggregator_bet,
                                                 retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

                                if re_line_changes:
                                    # Line changed again on SaveBet — give up
                                    print(f"⚠️ Line changed again on SaveBet re-submit: {re_line_changes}")
                                    error_result = {"success": False, "error": f"Line changed multiple times: {re_line_changes}", "response": save_response}
                                    time_taken = time.time() - start_time if start_time else None
                                    if not suppress_notifications:
                                        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                                                      retries_attempted=retries_attempted)
                                    return error_result

                            # Re-submit succeeded — fall through to TicketNumber extraction below

                        except RuntimeError as e:
                            err = str(e)
                            print(f"❌ SaveBet re-submit API failed: {err}")
                            if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
                                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                            return _fail(game, bet_to_place, f"SaveBet re-submit error: {err}",
                                         expected_vs_actual, start_time, is_aggregator_bet,
                                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)
                    else:
                        # New odds not acceptable — fail immediately
                        reason = []
                        if not new_odds_ok:
                            reason.append(f"odds {format_odds(expected_odds)} → {format_odds(new_line_odds)} not acceptable")
                        if not new_hcap_ok:
                            reason.append(f"handicap {expected_handicap} → {new_line_handicap} mismatch")
                        print(f"    ❌ New line rejected: {', '.join(reason)}")
                        error_result = {"success": False, "error": f"Line changed, {', '.join(reason)}", "response": save_response}
                        time_taken = time.time() - start_time if start_time else None
                        if not suppress_notifications:
                            send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                                          time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                                          retries_attempted=retries_attempted)
                        return error_result
                else:
                    # No new ID in line change — fall back to full refresh
                    if attempt < max_attempts:
                        time.sleep(0.5)
                        refreshed = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
                        if refreshed:
                            return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                                             start_time, is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
                    error_result = {"success": False, "error": f"Line changed (no new ID): {line_changes}", "response": save_response}
                    time_taken = time.time() - start_time if start_time else None
                    if not suppress_notifications:
                        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                                      retries_attempted=retries_attempted)
                    return error_result

        # ── Get TicketNumber (with DelayKey retries) ──
        ticket_number, save_response = _get_ticket_number(save_response, save_bet_payload, session)
        if not ticket_number:
            return _fail(game, bet_to_place, "No TicketNumber returned after retries",
                         expected_vs_actual, start_time, is_aggregator_bet, response=save_response,
                         retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)

        final_delay = save_response.get("DelaySeconds", 0)
        if final_delay > 0:
            print(f"⏳ Final delay: {final_delay}s")
            time.sleep(final_delay)

        print(f"🎫 TicketNumber: {ticket_number}")

        # ─────────────────────────────────────────────────────
        #  STEP 3: confirmBet
        # ─────────────────────────────────────────────────────
        confirm_payload = {"TicketNumber": ticket_number}

        with lock:
            _, confirm_raw, _ = timed_call_api(session.driver, session.current_token,
                                               CONFIRM_BET_URL, confirm_payload)

        confirm_response = json.loads(confirm_raw)
        print(f"📋 confirmBet response: {json.dumps(confirm_response)[:500]}")

        confirm_errors = confirm_response.get("Errors", confirm_response.get("errors", []))
        if confirm_errors:
            error_result = {"success": False, "error": f"confirmBet errors: {confirm_errors}",
                            "response": confirm_response}
            time_taken = time.time() - start_time if start_time else None
            if not suppress_notifications:
                send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                              time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                              retries_attempted=retries_attempted)
            return error_result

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
        if not suppress_notifications:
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
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"Exception placing bet: {e}", suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
        return _fail(game, bet_to_place, str(e), expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

def _extract_odds_from_wager_id(wager_id):
    """
    Extract odds from a wager ID string.
    Format: {sportId}_{gameId}_{handicap}_{odds}_{...}
    Example: '2_601103910_0_175_0_0_0' → 175
             '1_600964253_7.5_-112_0_0_0' → -112
    Returns int or None.
    """
    if not wager_id:
        return None
    try:
        parts = str(wager_id).split("_")
        if len(parts) >= 4:
            return int(parts[3])
    except (ValueError, IndexError):
        pass
    return None


def _extract_handicap_from_wager_id(wager_id):
    """
    Extract handicap from a wager ID string.
    Format: {sportId}_{gameId}_{handicap}_{odds}_{...}
    Example: '1_600964253_7.5_-110_0_0_0' → 7.5
             '2_601103910_0_175_0_0_0' → 0.0
    Returns float or None.
    """
    if not wager_id:
        return None
    try:
        parts = str(wager_id).split("_")
        if len(parts) >= 3:
            return float(parts[2])
    except (ValueError, IndexError):
        pass
    return None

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
        print(f"⚡ Odds within tolerance ({format_odds(exp_val)} → {format_odds(act_val)})")
        return True
    return False


def _fail(game, bet_to_place, error_msg, expected_vs_actual=None,
          start_time=None, is_aggregator_bet=False, response=None, retries_attempted=None,
          suppress_notifications=False):
    """Build a failure result and send notification."""
    error_result = {"success": False, "error": error_msg}
    if response:
        error_result["response"] = response
    time_taken = time.time() - start_time if start_time else None
    if not suppress_notifications:
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                      retries_attempted=retries_attempted)
    return error_result


def _refresh_and_match(game, bet_to_place, is_aggregator_bet):
    """Re-fetch live games and run full match_game_with_retry. Returns matched game or None."""
    sport_name = bet_to_place.get("sport_name", "").upper()
    payload = {
        "match_id": game.get("gn"),
        "bet_to_place": bet_to_place,
        "is_aggregator_bet": is_aggregator_bet,
    }
    matched, _, _ = match_game_with_retry(payload, max_retries=1)
    return matched


def _retry_on_busy_game(all_errors, error_msg, game, bet_to_place, expected_vs_actual,
                        attempt, start_time, is_aggregator_bet, retries_attempted, where="",
                        suppress_notifications=False, in_limit_retry=False):
    """Handle the book's per-game rate limit ('Hitting game too fast') and transient
    'Game is not available' errors with a spaced rematch + retry via place_bet.

    Returns a result dict when it owns the outcome (retry scheduled, or terminal fail
    after exhausting attempts). Returns None when the error is neither of these, so the
    caller can fall through to its own handling.
    """
    if not (errors_contain(all_errors, "hitting game too fast") or
            errors_contain(all_errors, "game is not available")):
        return None

    label = "Hitting game too fast" if errors_contain(all_errors, "hitting game too fast") else "Game is not available"
    prefix = f"{where} " if where else ""
    if attempt < _MAX_FETCH_RETRIES:
        print(f"🔄 {prefix}'{label}' — rematch + retry ({attempt + 1}/{_MAX_FETCH_RETRIES}, {_REMATCH_WAIT_S}s wait)")
        time.sleep(_REMATCH_WAIT_S)
        refreshed = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
        if not refreshed:
            total_retries = (retries_attempted or 0) + attempt
            return _fail(game, bet_to_place, error_msg, expected_vs_actual,
                         start_time, is_aggregator_bet, retries_attempted=total_retries, suppress_notifications=suppress_notifications)
        return place_bet(refreshed, bet_to_place, attempt + 1, _MAX_FETCH_RETRIES,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)

    total_retries = (retries_attempted or 0) + attempt - 1
    return _fail(game, bet_to_place, error_msg, expected_vs_actual,
                 start_time, is_aggregator_bet, retries_attempted=total_retries, suppress_notifications=suppress_notifications)


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet, retries_attempted=None,
                       trigger="", suppress_notifications=False, in_limit_retry=False):
    """Relogin, refresh game, retry place_bet."""
    print(f"🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    report_log.emit("slow_step", kind="relogin", trigger=trigger,
                    attempt=attempt, max_attempts=max_attempts,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
    relogin()
    time.sleep(1.5)
    refreshed = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)
    return _fail(game, bet_to_place, "Game not found after relogin", start_time=start_time,
                 is_aggregator_bet=is_aggregator_bet, retries_attempted=retries_attempted, suppress_notifications=suppress_notifications)


def _handle_min_wager_retry(errors, game, bet_to_place, attempt,
                            max_attempts, start_time, is_aggregator_bet, retries_attempted=None,
                            suppress_notifications=False, in_limit_retry=False):
    """If min wager error (≤$5), retry with adjusted amount. Returns result or None."""
    min_wager = extract_min_wager(errors)
    original = bet_to_place.get("amount", 0)

    if min_wager is None or min_wager > 5 or float(original) >= min_wager:
        return None

    print(f"💡 Amount ${original} below minimum ${min_wager} — retrying with ${min_wager}")
    adjusted = dict(bet_to_place, amount=min_wager)
    result = place_bet(game, adjusted, attempt=attempt, max_attempts=max_attempts,
                       start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                       retries_attempted=retries_attempted, suppress_notifications=suppress_notifications, in_limit_retry=in_limit_retry)

    if result.get("success") and not suppress_notifications:
        send_amount_adjusted_notification(game, original, min_wager)

    return result


# ── limit retry ladder ───────────────────────────────────────
STEP_DOWN_FACTOR = 0.9
STEP_DOWN_TRIES = 3


def limit_retry_amounts(effective_cap, original_amount):
    """
    The amounts to try after the book refuses a bet for exceeding a limit,
    best first.

    Two cases, because the book gives us two very different qualities of
    information:

      * It named a usable ceiling -> aim straight at it, then halve twice.
        Strictly better than blind decrements: asking $5,000 against a $1,000
        limit, a 10% step-down burns three round trips still over the line
        while the stated cap lands on the first retry.

      * It said "0 remaining to wager on this line" -> that number is NOT
        trustworthy. Betwar reports 0 remaining on over-limit refusals
        generally, not only when a line is genuinely spent (Zack,
        2026-09-01). We used to fail immediately on it and threw away bets
        that would have fit. The tell is in our own logs: a $500 bet refused
        against a $1,000 limit with "0 remaining" — which cannot both be true
        unless the line really was exhausted, and it was not.

        With no believable ceiling to aim at, walk the ORIGINAL amount down
        10% at a time and let the book decide.

    Caller skips any amount that is not strictly below what was just rejected,
    so a cap at or above the original naturally yields nothing to try.
    """
    original = float(original_amount or 0)
    if effective_cap > 0:
        return [effective_cap, effective_cap * 0.5, effective_cap * 0.25]
    return [
        original * (STEP_DOWN_FACTOR ** n) for n in range(1, STEP_DOWN_TRIES + 1)
    ]


def _handle_max_wager_limit_retry(errors, game, bet_to_place, expected_vs_actual,
                                   start_time, is_aggregator_bet, retries_attempted=None):
    """
    Handle a max-wager / account cap error, e.g. 'Exceeds your account setting
    limit of X' or 'Your maximum wager is X until N hours before the game time'.
    Retry sequence when the book names a usable ceiling: cap → 50% → 25% →
    fail. When it instead reports 'You have 0 remaining to wager on this
    line' — which it does on over-limit refusals generally, not just genuinely
    spent lines — that signal is ignored and the ORIGINAL amount is stepped
    down 10% at a time, three tries. See limit_retry_amounts.
    Inner retries run place_bet with in_limit_retry=True so they can never land
    back in this handler: the mutual recursion otherwise loops at the cap amount
    until the stack blows (took the server down 5x on 2026-08-23).
    Returns result or None if not applicable.
    """
    max_limit = extract_max_wager_limit(errors)
    if max_limit is None:
        return None

    original_amount = bet_to_place.get("amount", 0)
    remaining = extract_remaining_allowance(errors)
    effective_cap = max_limit if remaining is None else min(max_limit, remaining)
    remaining_note = f" (${remaining:,.2f} remaining on this line)" if remaining is not None else ""
    print(f"🚫 Account limit is ${max_limit:,.0f}{remaining_note}, bet was ${original_amount:,.0f}")

    retry_amounts = limit_retry_amounts(effective_cap, original_amount)
    if effective_cap <= 0:
        print(
            f"⚠️ Book claims $0 remaining; treating that as unreliable and "
            f"stepping down 10% from ${float(original_amount):,.2f}"
        )

    for i, retry_amount in enumerate(retry_amounts):
        retry_amount = round(retry_amount, 2)
        if retry_amount <= 0 or retry_amount >= float(original_amount):
            continue

        print(f"💡 Max limit retry {i + 1}/3: trying ${retry_amount:,.2f} (limit: ${max_limit:,.0f})")
        adjusted = dict(bet_to_place, amount=retry_amount)
        result = place_bet(game, adjusted, attempt=1, max_attempts=3,
                           start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                           retries_attempted=retries_attempted,
                           suppress_notifications=True, in_limit_retry=True)

        if result.get("success"):
            # Send the lower-limit notification instead of normal success
            time_taken = time.time() - start_time if start_time else None
            send_bet_lower_limit_notification(
                game, bet_to_place, result.get("save_response", {}),
                original_amount, retry_amount, max_limit,
                expected_vs_actual=expected_vs_actual,
                time_taken=time_taken,
                retries_attempted=retries_attempted,
            )
            return result

        # Check if the retry itself hit the same limit error — try next amount
        retry_error = result.get("error", "")
        if is_max_wager_limit_error(retry_error):
            print(f"⚠️ ${retry_amount:,.2f} still exceeds limit — trying lower amount")
            continue
        else:
            # Different error — stop retrying. The inner attempt ran with
            # notifications suppressed, so send the failure notification here.
            print(f"❌ Max limit retry failed with different error: {retry_error[:150]}")
            time_taken = time.time() - start_time if start_time else None
            send_bet_failure_notification(game, adjusted, result, expected_vs_actual,
                                          time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                          retries_attempted=retries_attempted)
            return result

    # All retry amounts failed (or none was lower than the rejected amount)
    ladder = "cap" if effective_cap > 0 else "10% step-down"
    print(f"❌ All max-limit retries failed ({ladder}, cap ${effective_cap:,.2f})")
    return _fail(game, bet_to_place,
                 f"Exceeds account limit of ${max_limit:,.0f} — all reduced amounts failed",
                 expected_vs_actual, start_time, is_aggregator_bet,
                 retries_attempted=retries_attempted)



def _get_ticket_number(save_response, save_bet_payload, session):
    """
    Extract TicketNumber from save response.
    If DelayKey present but no ticket, retry up to 3 times.
    Returns (ticket_number, updated_save_response).
    """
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
                _, retry_raw, _ = timed_call_api(session.driver, session.current_token,
                                                 SAVE_BET_URL, save_bet_payload)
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