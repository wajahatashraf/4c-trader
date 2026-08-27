# bet_placer.py
# ─────────────────────────────────────────────────────────────
# Single-step bet placement via ProcessTicket
# ─────────────────────────────────────────────────────────────

import json
import threading
import time
from contextlib import contextmanager

import report_log
from browser import timed_call_api, refresh_page
from config import (
    PROCESS_TICKET_URL, ADD_TO_WAGER_URL, MIN_BET_AMOUNT, WAGER_LOCK_TIMEOUT_S,
)
from game_matcher import match_game_with_retry
from odds import (
    normalize_team, extract_line_data, format_odds, odds_within_tolerance,
    extract_max_wager_limit,
)
from session import lock, wager_lock, relogin
from telegram import (
    send_bet_success_notification, send_bet_failure_notification,
    send_bet_lower_limit_notification,
)


# ═══════════════════════════════════════════════════════════════
#  SESSION-TAKEOVER DETECTION  (Phase 1b, ported from bone)
# ═══════════════════════════════════════════════════════════════

# betamapola's wording when another login on the same account kicks our JWT.
# Detected only on write-side endpoints (ProcessTicket / AddToWager) —
# read-side GetSportOffering keeps returning normal data even after takeover.
_TAKEOVER_PHRASES = (
    "another user has taken over your session",
    "another user has taken over",
)


def _is_takeover_error(msg) -> bool:
    if not msg:
        return False
    low = str(msg).lower()
    return any(p in low for p in _TAKEOVER_PHRASES)


def _mark_session_dead_if_takeover(msg, where: str) -> bool:
    """If `msg` matches a takeover phrase, flip session.session_dead so the
    background health check forces an immediate relogin. Returns True iff
    the flag was just set. Idempotent if already set."""
    if not _is_takeover_error(msg):
        return False
    import session as _s
    if not _s.session_dead:
        _s.session_dead = True
        _s.session_dead_reason = f"{where}: {str(msg)[:200]}"
        print(f"☠️ Session marked DEAD (write-side takeover detected at {where})")
    return True


# ═══════════════════════════════════════════════════════════════
#  CONTROL CODE + WAGER TYPE MAPPING
# ═══════════════════════════════════════════════════════════════

def _get_fresh_wgbs(session):
    """
    Get a fresh wGBS value for bet placement.

    Priority:
      1. Extract live from browser's AngularJS scope (most accurate)
      2. Use the session-stored value from login
      3. Generate a random fallback matching the site's formula
    """
    import random
    from browser import extract_wgbs

    # Method 1: Try to get fresh value from the live browser
    if session.driver is not None:
        try:
            fresh_wgbs = extract_wgbs(session.driver)
            if fresh_wgbs is not None:
                session.wgbs_value = fresh_wgbs  # update session with fresh value
                return fresh_wgbs
        except Exception as e:
            print(f"⚠️ Failed to extract fresh wGBS from browser: {e}")

    # Method 2: Use session-stored value
    if session.wgbs_value is not None:
        return session.wgbs_value

    # Method 3: Generate random fallback (matches site's Math.random() * 69 + 1)
    fallback = random.random() * 69 + 1
    print(f"⚠️ Generated random wGBS fallback: {fallback}")
    session.wgbs_value = fallback
    return fallback


def _get_control_code(bet_type, team):
    """
    Map (bet_type, team) → ControlCode for ProcessTicket.

    Spread:
        visitor → "S1"   (Team1 spread)
        home    → "S2"   (Team2 spread)

    MoneyLine:
        visitor → "M1"
        home    → "M2"
        draw    → "M3"   (1X2 soccer — DGS GBSWebLibs convention; assumed
                          identical on betamapola.com since it shares the
                          same ASMX stack as bone.ag)

    Total (over/under):
        over / visitor → "L1"
        under / home   → "L2"
    """
    team = normalize_team(team)
    prefix = {"spread": "S", "moneyline": "M", "total": "L"}.get(bet_type, "S")

    if bet_type in ("spread", "moneyline"):
        if team == "visitor":
            return f"{prefix}1"
        elif team == "home":
            return f"{prefix}2"
        elif team == "draw" and bet_type == "moneyline":
            return "M3"

    elif bet_type == "total":
        if team in ("over", "visitor"):
            return f"{prefix}1"
        elif team in ("under", "home"):
            return f"{prefix}2"

    return None


def _get_sub_wager_type(bet_type):
    """Map bet_type → subWagerType for AddToWager."""
    return {"spread": "S", "moneyline": "M", "total": "L"}.get(bet_type, "S")


def _get_chosen_team_idx(bet_type, team):
    """
    Map (bet_type, team) → chosenTeamIdx string for AddToWager.
    visitor/over → "1", home/under → "2", draw → "3" (1X2 soccer ML).
    """
    team = normalize_team(team)
    if team in ("visitor", "over"):
        return "1"
    if team in ("home", "under"):
        return "2"
    if team == "draw":
        return "3"
    return "1"


# ═══════════════════════════════════════════════════════════════
#  CALCULATE TO-WIN AMOUNT
# ═══════════════════════════════════════════════════════════════

def _calculate_to_win(risk_amount, american_odds):
    """Calculate the to-win amount from risk amount and American odds."""
    try:
        odds = int(american_odds)
        if odds > 0:
            return round(risk_amount * (odds / 100), 2)
        else:
            return round(risk_amount * (100 / abs(odds)), 2)
    except (ValueError, TypeError, ZeroDivisionError):
        return round(risk_amount, 2)


# ═══════════════════════════════════════════════════════════════
#  PLACE BET  (single call: ProcessTicket)
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False, retries_attempted=None):
    """Serialize the whole placement flow, then run it.

    AddToWager and ProcessTicket are two calls against one server-side wager
    slip, so they have to be atomic with respect to other bets — see wager_lock
    in session.py. Re-entrant, so the retry helpers and the max-wager cascade
    re-enter freely on the same thread and keep holding it across a relogin.
    """
    t0 = time.time()
    if not wager_lock.acquire(timeout=WAGER_LOCK_TIMEOUT_S):
        waited = time.time() - t0
        print(f"⏳ Wager lock still held after {waited:.1f}s — abandoning bet")
        report_log.emit("slow_step", kind="wager_lock_timeout",
                        elapsed_s=round(waited, 3))
        return {"success": False,
                "error": f"another bet held the wager lock for {waited:.1f}s"}
    try:
        waited = time.time() - t0
        if waited > 0.1:
            print(f"⏳ Waited {waited:.2f}s for the wager lock")
            report_log.emit("slow_step", kind="wager_lock_wait",
                            elapsed_s=round(waited, 3))
        return _place_bet_locked(game, bet_to_place, attempt, max_attempts,
                                 start_time, is_aggregator_bet, retries_attempted)
    finally:
        wager_lock.release()


def _place_bet_locked(game, bet_to_place, attempt=1, max_attempts=3,
                      start_time=None, is_aggregator_bet=False, retries_attempted=None):
    """
    Place a bet on Amapola via a single ProcessTicket call.
    """
    import session

    # Use the current bet placement attempt as the retry count for notifications
    retries_attempted = attempt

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

    # ── Build ControlCode ──
    control_code = _get_control_code(bet_type, team)
    game_number = game.get("GameNum")
    # Forward the matched PeriodNumber so F5-MLB / 1H wagers land on the
    # partial-game row. game_matcher already filtered candidates on period, so
    # game["PeriodNumber"] is the period we want (full game = 0).
    period_number = int(game.get("PeriodNumber") or 0)

    if not control_code:
        return _fail(game, bet_to_place, f"Cannot map ControlCode for {bet_type}/{team}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    # ── Calculate amounts ──
    risk_amount = bet_to_place["amount"]
    final_price = int(actual_odds) if actual_odds is not None else 0
    final_line = float(actual_handicap) if actual_handicap is not None else 0
    to_win_amount = _calculate_to_win(risk_amount, final_price)

    # ── Extract wGBS — try fresh from browser, then session, then generate ──
    wgbs_value = _get_fresh_wgbs(session)
    if wgbs_value is not None:
        print(f"🔑 Using wGBS: {wgbs_value}")
    else:
        print("⚠️ wGBS not available — omitting from payloads")

    sub_wager_type = _get_sub_wager_type(bet_type)
    chosen_team_idx = _get_chosen_team_idx(bet_type, team)

    # ─────────────────────────────────────────────────────────
    #  Step 1: AddToWager — register the line in the session
    # ─────────────────────────────────────────────────────────
    add_to_wager_payload = {
        "subWagerType": sub_wager_type,
        "gameNumber": game_number,
        "periodNumber": period_number,
        "chosenTeamIdx": chosen_team_idx,
        "riskAmt": 0,
        "toWinAmt": 0,
        "isLineUpdate": False,
        "keepOpenPlay": False,
    }
    if wgbs_value is not None:
        add_to_wager_payload["wGBS"] = wgbs_value

    print(f"📋 AddToWager: game={game_number}, subWagerType={sub_wager_type}, "
          f"chosenTeamIdx={chosen_team_idx}")
    print(f"📤 AddToWager REQUEST (full payload): {json.dumps(add_to_wager_payload)}")

    try:
        with lock:
            _, add_raw, add_dur = timed_call_api(
                session.driver, session.current_token, ADD_TO_WAGER_URL, add_to_wager_payload
            )
        print(f"📡 AddToWager response ({add_dur:.2f}s): {add_raw[:300]}")

        add_resp = json.loads(add_raw)
        add_d = add_resp.get("d", {})
        if not add_d.get("IsSuccess", False):
            err_msg = add_d.get("Message", "AddToWager failed")
            session_expired = add_d.get("SessionExpired", False)
            print(f"❌ AddToWager not successful: {err_msg}")
            _mark_session_dead_if_takeover(err_msg, where="AddToWager")
            # If auth expired, relogin and retry the whole flow
            if attempt < max_attempts and (session_expired or any(kw in err_msg.lower() for kw in ("session", "expired", "login"))):
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger=f"AddToWager: {err_msg}")
            # "Wager already processed." (Code 1): either a previous attempt's
            # write actually landed (response lost) or GBS slip-state noise
            # (fresh session / consumed wGBS). Never guess — check the book's
            # pending-wager list and recover the fill or retry accordingly.
            if "already processed" in err_msg.lower():
                return _handle_already_processed(
                    game, bet_to_place, err_msg, "AddToWager", sport_name,
                    attempt, max_attempts, expected_vs_actual,
                    start_time, is_aggregator_bet,
                    retries_attempted=retries_attempted)
            # "No active lines present" (Code 1): the post-relogin retry reuses the
            # already-matched game, but a freshly logged-in session sometimes has no
            # offering state yet, so GBS refuses the wager. One offering re-fetch
            # registers the lines with this session and re-validates the price
            # before retrying (worsened-beyond-tolerance prices still reject).
            if attempt < max_attempts and "no active lines" in err_msg.lower():
                return _retry_without_relogin(game, bet_to_place, sport_name, attempt, max_attempts,
                                              start_time, is_aggregator_bet,
                                              retries_attempted=retries_attempted,
                                              trigger=f"AddToWager: {err_msg}")
            return _fail(game, bet_to_place, f"AddToWager error: {err_msg}",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted)

        print("✅ AddToWager succeeded — line registered in session")

    except RuntimeError as e:
        err = str(e)
        print(f"❌ AddToWager API failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"AddToWager API: {err}")
        return _fail(game, bet_to_place, f"AddToWager error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    # ─────────────────────────────────────────────────────────
    #  Step 2: ProcessTicket — confirm and place the bet
    # ─────────────────────────────────────────────────────────
    process_payload = {
        "password": "",
        "useFreePlay": False,
        "teaserName": "",
        "arbc": False,
        "openPlayTotalPicks": 0,
        "wagerTypeId": 0,
        "wagersData": [{
            "RiskAmount": risk_amount,
            "ToWinAmount": to_win_amount,
            "RrAmount": 0,
            "WagerAmt": risk_amount,
            "ControlCode": control_code,
            "FinalLine": final_line,
            "FinalPrice": final_price,
            # Fixed price: carry an explicit price so GBS locks this wager in at
            # the American odds we matched instead of re-pricing at the current
            # line. Mirrors the UI's ProcessTicket request.
            "FinalMoney": final_price,
            "GameNum": game_number,
            "PeriodNumber": period_number,
            "PlayCount": 0,
            "RifTicketNumber": 0,
            "RifWagerNumber": 0,
            "RifWinOnlyFlag": False,
            "RoundRobinValue": 0,
            "AmountEntered": "RiskAmt",
            "ArAmount": None,
            # Action (not listed pitchers): no pitcher requirement, so the bet
            # stands regardless of who starts. false = action; true = listed
            # pitchers (voids on a pitching change). Two wire details GBS is
            # strict about, both verified against the site's own ProcessTicket
            # request:
            #   - boolean false, NOT the string "N" (the string triggered the
            #     ProcessTicket SERVER_500 — see commit 2a2fcfd).
            #   - lowercase key "pitcher1ReqFlag"; GBS binds it case-sensitively,
            #     so capital "Pitcher1ReqFlag" is ignored and silently falls back
            #     to the server default. Keep it lowercase to match the UI.
            "pitcher1ReqFlag": False,
            "pitcher2ReqFlag": False,
        }],
    }
    if wgbs_value is not None:
        process_payload["wGBS"] = wgbs_value

    print(f"📦 ProcessTicket: game={game_number}, control={control_code}, "
          f"line={final_line}, price={format_odds(final_price)}, "
          f"risk=${risk_amount}, toWin=${to_win_amount}")
    print(f"📤 ProcessTicket REQUEST (full payload): {json.dumps(process_payload)}")

    try:
        with lock:
            _, process_raw, _ = timed_call_api(
                session.driver, session.current_token, PROCESS_TICKET_URL, process_payload
            )
    except RuntimeError as e:
        err = str(e)
        print(f"❌ ProcessTicket API failed: {err}")
        if attempt < max_attempts and ("AUTH_EXPIRED" in err or "SERVER_500" in err):
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"ProcessTicket API: {err}")
        return _fail(game, bet_to_place, f"ProcessTicket error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    try:
        if not process_raw or not process_raw.strip():
            print("❌ ProcessTicket returned empty response")
            if attempt < max_attempts:
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger="ProcessTicket returned empty response")
            return _fail(game, bet_to_place, "ProcessTicket returned empty response",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted)

        process_response = json.loads(process_raw)
        print(f"📋 ProcessTicket response: {json.dumps(process_response)[:500]}")

        # ── Parse ProcessTicket response ──
        pd = process_response.get("d", {})
        if not pd.get("IsSuccess", False):
            error_msg = pd.get("Message", "ProcessTicket failed")
            pt_session_expired = pd.get("SessionExpired", False)
            print(f"❌ ProcessTicket not successful: {error_msg}")
            _mark_session_dead_if_takeover(error_msg, where="ProcessTicket")

            # Session expired — relogin and retry immediately
            if attempt < max_attempts and pt_session_expired:
                print("🔑 ProcessTicket: SessionExpired=true — relogin and retry")
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger=f"ProcessTicket SessionExpired: {error_msg}")

            # "already processed" — the wager may genuinely have landed (lost
            # response) or the slip token was consumed without a fill. Check
            # the book's pending list: recover the fill, or retry on verified
            # absence, or fail closed if the check itself fails.
            if "already processed" in error_msg.lower():
                return _handle_already_processed(
                    game, bet_to_place, error_msg, "ProcessTicket", sport_name,
                    attempt, max_attempts, expected_vs_actual,
                    start_time, is_aggregator_bet,
                    retries_attempted=retries_attempted, response=process_response)

            # "Exceeds maximum wager amount … the limit is: <X>" — book is telling us
            # the cap. Cascade retries at decreasing % of that cap so a smaller bet
            # still lands. Only triggers when the error contains a parseable limit
            # value; if the book sends a max-wager error without a number, falls
            # through to the non-retryable branch below.
            if "maximum wager amount" in error_msg.lower() or "exceeds your account setting limit" in error_msg.lower():
                limit_result = _handle_max_wager_limit_retry(
                    error_msg, game, bet_to_place,
                    expected_vs_actual, start_time, is_aggregator_bet,
                    retries_attempted=retries_attempted,
                )
                if limit_result is not None:
                    return limit_result

            # Non-retryable errors — fail immediately, no point retrying with same params
            _non_retryable_keywords = [
                "below minimum wager",
                "minimum wager amount",
                "above maximum wager",
                "maximum wager amount",
                "wager limit",
                "account is inactive",
                "account suspended",
            ]
            if any(kw in error_msg.lower() for kw in _non_retryable_keywords):
                print(f"🚫 Non-retryable error: '{error_msg}' — failing immediately (no retry)")
                return _fail(game, bet_to_place, error_msg,
                             expected_vs_actual, start_time, is_aggregator_bet,
                             response=process_response, retries_attempted=retries_attempted)

            # Transient/race errors that just need a fresh wGBS + offering re-fetch:
            # - "WagerLimitTime TIMEOUT" / "couldn't process your request" — server hiccup
            # - "Please refresh and retry" — explicit hint from the book
            # - "Line has changed, must re-bet or cancel" — book moved the line between
            #   AddToWager and ProcessTicket. A page refresh re-fetches the live offering
            #   and the retry will re-match at the new price (better-for-us prices are
            #   accepted; risk amount stays fixed at bet_to_place["amount"], only
            #   to_win is recomputed from the new price; worsened-beyond-tolerance
            #   prices are rejected by _are_odds_acceptable on the retry).
            _refresh_retryable_keywords = [
                "wagerlimittime timeout",
                "please refresh and retry",
                "couldn't process your request",
                "line has changed",
            ]
            if attempt < max_attempts and any(kw in error_msg.lower() for kw in _refresh_retryable_keywords):
                # A "line has changed" error means the book moved the price, so we
                # MUST re-fetch the offering and re-validate odds before retrying.
                # Timeout-class hiccups ("WagerLimitTime TIMEOUT", "couldn't process
                # your request", "please refresh and retry") do NOT move the line —
                # the odds we already validated are still good, so reuse the matched
                # game and skip the ~1s offering re-fetch.
                line_changed = "line has changed" in error_msg.lower()
                print(f"🔄 ProcessTicket error '{error_msg[:80]}' — refreshing page and retry "
                      f"(attempt {attempt + 1}/{max_attempts}, refetch={line_changed})...")
                return _refresh_page_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                               start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                               trigger=f"ProcessTicket: {error_msg}", refetch=line_changed)

            # Any other unknown error — relogin and retry as last resort
            if attempt < max_attempts:
                print(f"🔄 ProcessTicket error '{error_msg[:80]}' — relogin and retry (attempt {attempt + 1}/{max_attempts})...")
                time.sleep(1)
                return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                          start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                          trigger=f"ProcessTicket: {error_msg}")

            return _fail(game, bet_to_place, error_msg,
                         expected_vs_actual, start_time, is_aggregator_bet,
                         response=process_response, retries_attempted=retries_attempted)

        process_data = pd.get("Data") or {}
        ticket_number = process_data.get("TicketNumber")

        if not ticket_number:
            return _fail(game, bet_to_place, "No TicketNumber in ProcessTicket response",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         response=process_response, retries_attempted=retries_attempted)

        # Check for item-level errors
        game_wager_items = process_data.get("GameWagerItems", [])
        if game_wager_items:
            item = game_wager_items[0]
            if item.get("HasError", False):
                err_msg = item.get("ValidationErrorMessage") or item.get("ErrorMessage", "Item error")
                return _fail(game, bet_to_place, f"ProcessTicket item error: {err_msg}",
                             expected_vs_actual, start_time, is_aggregator_bet,
                             response=process_response, retries_attempted=retries_attempted)

        # ── SUCCESS ──
        print(f"✅ Bet placed and confirmed! Ticket: {ticket_number}")

        # Build compat response for notifications
        compat_save_response = {
            "TicketNumber": ticket_number,
            "Bets": [{
                "Risk": risk_amount,
                "Win": to_win_amount,
            }],
        }

        if game_wager_items:
            item = game_wager_items[0]
            compat_save_response["Bets"] = [{
                "Risk": item.get("RiskAmt", risk_amount),
                "Win": item.get("ToWinAmt", to_win_amount),
                "BetItems": [{
                    "Odds": item.get("FinalPrice", final_price),
                }],
            }]

        result = {
            "success": True,
            "attempts": attempt,
            "ticket_number": ticket_number,
            "save_response": compat_save_response,
            "confirm_response": process_response,
        }
        time_taken = time.time() - start_time if start_time else None
        if not _notifications_suppressed():
            send_bet_success_notification(
                game, bet_to_place, compat_save_response,
                expected_vs_actual if odds_changed else None,
                time_taken, is_aggregator_bet=is_aggregator_bet,
                retries_attempted=retries_attempted,
            )
        return result

    except Exception as e:
        print(f"❌ Exception placing bet: {e}")
        import traceback
        traceback.print_exc()
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"Exception placing bet: {e}")
        return _fail(game, bet_to_place, str(e), expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

# ── Notification suppression (max-wager cascade) ──
# The cascade probes reduced amounts with inner place_bet() calls whose
# individual outcomes must not each fire a Telegram message — the cascade
# sends one summary itself. A suppress_notifications parameter can't cover
# this: the retry helpers (_relogin_and_retry & co.) re-enter place_bet and
# every call site would have to thread the flag (2026-07-16 on bone: an
# inner $1 probe's post-relogin retry sent its own BET FAILED alongside the
# cascade's summary). Instead the whole synchronous call tree is gated via a
# thread-local depth counter — thread-local so concurrent bets in other
# handler threads notify normally, a depth counter so nested cascades
# unwind correctly.
_suppress_tls = threading.local()


@contextmanager
def _suppressed_notifications():
    _suppress_tls.depth = getattr(_suppress_tls, "depth", 0) + 1
    try:
        yield
    finally:
        _suppress_tls.depth -= 1


def _notifications_suppressed():
    return getattr(_suppress_tls, "depth", 0) > 0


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
          start_time=None, is_aggregator_bet=False, response=None, retries_attempted=None,
          book_check=None):
    error_result = {"success": False, "error": error_msg}
    if response:
        error_result["response"] = response
    # Book-side truth check: _fail only fires on the bet path, i.e. after (or
    # while retrying) a write attempt, so before telling anyone the bet failed,
    # ask the live pending-wager list whether it actually landed. Callers that
    # already ran the check pass its (status, row) in to avoid a second fetch.
    game_num = game.get("GameNum") if isinstance(game, dict) else None
    if book_check is None and game_num is not None:
        import session as _session
        from monitors import find_pending_wager_for_game
        book_check = find_pending_wager_for_game(
            _session.driver, _session.current_token, game_num)
    if book_check is not None:
        status, row = book_check
        error_result["book_check"] = status
        if status == "found":
            ticket = row.get("TicketNumber")
            error_result["book_ticket"] = ticket
            print(f"🚨 Failed bet IS on the book — ticket {ticket} (do NOT re-bet)")
            report_log.emit("phantom_fill_detected", match_id=game_num,
                            ticket=ticket, error=str(error_msg)[:200])
    time_taken = time.time() - start_time if start_time else None
    if not _notifications_suppressed():
        send_bet_failure_notification(game, bet_to_place, error_result, expected_vs_actual,
                                      time_taken=time_taken, is_aggregator_bet=is_aggregator_bet,
                                      retries_attempted=retries_attempted)
    return error_result


def _handle_already_processed(game, bet_to_place, error_msg, where, sport_name,
                              attempt, max_attempts, expected_vs_actual,
                              start_time, is_aggregator_bet,
                              retries_attempted=None, response=None):
    """Disambiguate 'Wager already processed.' against the book's own
    pending-wager list instead of guessing:
      found   → the wager actually landed (e.g. the response to a successful
                write got lost) — report the FILL with the real ticket number
                so the seeder records it and never re-bets.
      absent  → GBS slip-state noise (fresh session / consumed wGBS token) —
                one offering re-fetch retry is safe.
      unknown → the check itself failed; fail closed (retrying without proof
                of absence risks a double bet)."""
    import session as _session
    from monitors import find_pending_wager_for_game
    game_num = game.get("GameNum")
    status, row = find_pending_wager_for_game(
        _session.driver, _session.current_token, game_num)

    if status == "found":
        ticket = row.get("TicketNumber")
        # Reports.asmx amounts arrive in cents (AmountWagered 65000 == $650).
        to_win = row.get("ToWinAmount")
        to_win_dollars = round(to_win / 100.0, 2) if isinstance(to_win, (int, float)) else ""
        print(f"✅ '{error_msg}' at {where} but wager IS on the book — "
              f"ticket {ticket}; reporting as fill")
        report_log.emit("phantom_fill_recovered", match_id=game_num,
                        ticket=ticket, where=where, trigger=str(error_msg)[:200])
        compat_save_response = {
            "TicketNumber": ticket,
            "Bets": [{
                "Risk": bet_to_place.get("amount"),
                "Win": to_win_dollars,
                "BetItems": [{"Odds": row.get("FinalMoney")}],
            }],
        }
        time_taken = time.time() - start_time if start_time else None
        if not _notifications_suppressed():
            send_bet_success_notification(
                game, bet_to_place, compat_save_response, None, time_taken,
                is_aggregator_bet=is_aggregator_bet,
                retries_attempted=retries_attempted,
                note=f"recovered via pending-wagers check after '{error_msg}'",
            )
        return {
            "success": True,
            "attempts": attempt,
            "ticket_number": ticket,
            "save_response": compat_save_response,
            "recovered_from": f"{where}: {error_msg}",
        }

    if status == "absent" and attempt < max_attempts:
        print(f"🔄 '{error_msg}' at {where}, verified NOT on book — "
              f"slip-state noise; re-fetch offering and retry")
        return _retry_without_relogin(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet,
                                      retries_attempted=retries_attempted,
                                      trigger=f"{where}: {error_msg} (verified absent on book)")

    return _fail(game, bet_to_place, f"{where} error: {error_msg}",
                 expected_vs_actual, start_time, is_aggregator_bet,
                 response=response, retries_attempted=retries_attempted,
                 book_check=(status, row))


def _refresh_and_match(game, bet_to_place, is_aggregator_bet):
    """Re-fetch live games and run match_game_with_retry. Returns (matched_game, mismatch_info)."""
    payload = {
        "match_id": game.get("GameNum"),
        "bet_to_place": bet_to_place,
        "is_aggregator_bet": is_aggregator_bet,
    }
    matched, mismatch, _ = match_game_with_retry(payload, max_retries=1)
    return matched, mismatch


def _build_mismatch_error(mismatch):
    """Build a descriptive error message from mismatch data."""
    if not mismatch:
        return "Game not found after retry"

    m = mismatch[0]
    # If it's a "not found" error, say so
    if "not found" in str(m.get("error", "")).lower():
        return "Game not found in live data after retry"

    # Otherwise it's an odds/handicap mismatch — build a descriptive message
    parts = []
    if not m.get("handicap_match", True):
        parts.append(f"Handicap changed: {m.get('expected_handicap')} → {m.get('actual_handicap')}")
    if not m.get("odds_exact", True) and not m.get("odds_better", False):
        parts.append(f"Odds worsened: {format_odds(m.get('expected_odds'))} → {format_odds(m.get('actual_odds'))}")

    if parts:
        return "Mismatch after retry: " + ", ".join(parts)
    return "Odds/Handicap mismatch after retry"


def _refresh_page_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                            start_time, is_aggregator_bet, retries_attempted=None,
                            trigger="", refetch=True):
    """Refresh the page to clear dirty wager state, then retry the flow.

    When ``refetch`` is False (timeout-class hiccup), the already-matched ``game``
    is reused as-is — the line didn't move, so re-downloading and re-matching the
    full offering would just add latency. When True (e.g. "line has changed"), the
    offering is re-fetched and re-validated before retrying.
    """
    import session

    print(f"🔄 Page refresh and retry (attempt {attempt + 1}/{max_attempts})")
    report_log.emit("slow_step", kind="page_refresh", trigger=trigger,
                    attempt=attempt, max_attempts=max_attempts,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
    with lock:
        if session.driver is not None:
            refresh_page(session.driver)
        else:
            print("⚠️ No driver for page refresh — falling back to relogin")
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted)

    if not refetch:
        # Server hiccup, not a line move — odds already validated are still valid.
        print("⚡ Reusing already-matched game (skipping offering re-fetch)")
        return place_bet(game, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)

    refreshed, mismatch = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
    error_msg = _build_mismatch_error(mismatch)
    return _fail(game, bet_to_place, error_msg,
                 start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                 retries_attempted=retries_attempted)


def _handle_max_wager_limit_retry(error_msg, game, bet_to_place,
                                  expected_vs_actual, start_time,
                                  is_aggregator_bet, retries_attempted=None):
    """Handle betamapola 'Exceeds maximum wager amount' by cascading retries at
    decreasing percentages of the book's parsed limit.

    Cascade: [100%, 80%, 60%, 40%, 20%] of the parsed cap. Stops on the first
    success and sends a single 'BET PLACED — REDUCED AMOUNT' notification.
    If all 5 attempts fail, returns a _fail() result that surfaces to the
    standard failure-notification path with a summary of what was tried.

    Returns the inner place_bet result on success/fail, or None if the error
    message didn't contain a parseable limit (caller falls through to
    non-retryable handling).
    """
    max_limit = extract_max_wager_limit(error_msg)
    if max_limit is None or max_limit <= 0:
        return None

    original_amount = bet_to_place.get("amount", 0)
    try:
        original_amount_f = float(original_amount)
    except (TypeError, ValueError):
        original_amount_f = 0.0

    if original_amount_f and max_limit >= original_amount_f:
        # Book limit is at-or-above what we already tried — retrying at the
        # same amount would just hit the same error. Bail and let upstream fail.
        return None

    if max_limit < MIN_BET_AMOUNT:
        # A cap this low means the book has circled the line down to nothing
        # (observed on bone 2026-07-16: WNBA spread capped at $1.00, where
        # the $1 probe then failed the book's own $1 to-win minimum — a
        # guaranteed catch-22 at negative odds). Fail fast instead of
        # burning probe bets and a relogin on an unbettable line.
        print(f"🚫 Book cap ${max_limit:,.2f} is under the ${MIN_BET_AMOUNT:g} "
              f"floor — line effectively off, not retrying")
        return _fail(game, bet_to_place,
                     f"Book capped this line at ${max_limit:,.2f} (under the "
                     f"${MIN_BET_AMOUNT:g} floor) — line effectively off, not retrying",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    # Absolute-percentage cascade: each step is 20% less than the parsed cap,
    # not 20% less than the prior step.
    pct_steps = [1.0, 0.8, 0.6, 0.4, 0.2]
    # Steps below the book/config minimum are guaranteed "below minimum
    # wager" rejections — stop the cascade instead of probing them.
    MIN_RETRY_AMOUNT = MIN_BET_AMOUNT

    print(f"💡 Book max-wager cap is ${max_limit:,.2f} (requested ${original_amount_f:,.2f}) "
          f"— cascading retries at {[int(p*100) for p in pct_steps]}% of cap")
    report_log.emit("slow_step", kind="max_wager_limit_retry",
                    trigger=error_msg, requested=original_amount_f,
                    limit=max_limit,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)

    attempts = []  # [(retry_amount, error_str_or_None), ...] for failure summary
    for i, pct in enumerate(pct_steps, start=1):
        retry_amount = round(max_limit * pct, 2)
        if retry_amount < MIN_RETRY_AMOUNT:
            print(f"⚠️ Step {i}/{len(pct_steps)} at ${retry_amount:.2f} is below "
                  f"${MIN_RETRY_AMOUNT:.2f} floor — stopping cascade")
            break

        print(f"💡 Max-wager cascade {i}/{len(pct_steps)}: trying ${retry_amount:,.2f} "
              f"({int(pct*100)}% of ${max_limit:,.2f} cap)")

        adjusted = dict(bet_to_place, amount=retry_amount)
        with _suppressed_notifications():
            result = place_bet(game, adjusted, attempt=1, max_attempts=3,
                               start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                               retries_attempted=retries_attempted)

        if result.get("success"):
            time_taken = time.time() - start_time if start_time else None
            if not _notifications_suppressed():
                send_bet_lower_limit_notification(
                    game, bet_to_place, result.get("save_response", {}),
                    original_amount_f, retry_amount, max_limit,
                    expected_vs_actual=expected_vs_actual,
                    time_taken=time_taken,
                    retries_attempted=retries_attempted,
                )
            return result

        retry_error = result.get("error", "") or ""
        attempts.append((retry_amount, retry_error[:120]))

        # If the inner retry produced a *different* error class (not another
        # max-wager error), it's pointless to keep reducing — surface it now.
        re_err_lower = retry_error.lower()
        if "maximum wager amount" not in re_err_lower \
                and "exceeds your account setting limit" not in re_err_lower \
                and "max-wager retry" not in re_err_lower:
            print(f"❌ Cascade step {i} hit a different error — stopping: {retry_error[:160]}")
            return _fail(game, bet_to_place,
                         f"Max-wager retry at ${retry_amount:,.2f} failed with "
                         f"non-limit error: {retry_error[:160]}",
                         expected_vs_actual, start_time, is_aggregator_bet,
                         retries_attempted=retries_attempted)

    # All cascade steps exhausted without success.
    summary = "; ".join(f"${amt:,.2f}→fail" for amt, _ in attempts) or "no attempts"
    print(f"❌ Max-wager cascade fully exhausted: {summary}")
    return _fail(game, bet_to_place,
                 f"Exceeds max wager (cap ${max_limit:,.2f}) — "
                 f"all {len(attempts)} reduced amounts failed: {summary}",
                 expected_vs_actual, start_time, is_aggregator_bet,
                 retries_attempted=retries_attempted)


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet, retries_attempted=None,
                       trigger=""):
    print(f"🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    report_log.emit("slow_step", kind="relogin", trigger=trigger,
                    attempt=attempt, max_attempts=max_attempts,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
    relogin()
    # Was time.sleep(1.5). relogin() already blocks until the fresh JWT is
    # extracted, so this is only settle padding — keep it short on the bet path.
    time.sleep(0.5)
    # The offering re-fetch is NOT an optimization target: a freshly logged-in
    # GBS session has no offering/slip state registered, and skipping the
    # re-fetch made AddToWager/ProcessTicket fail in three disguises ("No
    # active lines present", "Wager already processed.", "Below Minimum wager
    # amount for 0" — the book saw a $0 wager). Re-fetching registers the
    # offering with the new session and re-validates the line, like bone.
    refreshed, mismatch = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
    error_msg = _build_mismatch_error(mismatch)
    return _fail(game, bet_to_place, error_msg,
                 start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                 retries_attempted=retries_attempted)


def _retry_without_relogin(game, bet_to_place, sport_name, attempt, max_attempts,
                           start_time, is_aggregator_bet, retries_attempted=None,
                           trigger=""):
    """Retry the full AddToWager → ProcessTicket flow without relogin (for non-session errors)."""
    print(f"🔄 Re-fetch offering and retry without relogin (attempt {attempt + 1}/{max_attempts})")
    report_log.emit("slow_step", kind="offering_refetch", trigger=trigger,
                    attempt=attempt, max_attempts=max_attempts,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
    refreshed, mismatch = _refresh_and_match(game, bet_to_place, is_aggregator_bet)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
    error_msg = _build_mismatch_error(mismatch)
    return _fail(game, bet_to_place, error_msg,
                 start_time=start_time, is_aggregator_bet=is_aggregator_bet,
                 retries_attempted=retries_attempted)