# bet_placer.py
# ─────────────────────────────────────────────────────────────
# 3-step bet placement: compile → send → readback
# Max wager retry, payload builders
# ─────────────────────────────────────────────────────────────

import json
import threading
import time

import report_log
from game_matcher import fetch_live_games, wager_post
from odds import normalize_team, extract_line_data, format_odds, odds_within_tolerance, get_team_names, extract_max_wager
from session import lock, relogin
from telegram import (
    send_telegram_message,
    send_failed_bet_message,
    send_bet_success_notification,
    send_bet_failure_notification,
    route_notification,
    _fmt_odds,
)


# ═══════════════════════════════════════════════════════════════
#  BET TYPE CODES
# ═══════════════════════════════════════════════════════════════

# Bets[].Id = "{gameId}_{betTypeCode}_{base}_{price}"
#
# DRAW_PLAY_CODE: the DGS "play" code for the soccer 1x2 draw selection. It
# extends the legacy moneyline space (4=visitor, 5=home) with 6. NOTE: the DGS
# compile endpoint accepts any code without erroring, so 6 could not be
# confirmed via a validate-only probe — confirm with a live /v1/wagers/0/send
# against a World Cup game before relying on it in PROD. Keep this in sync with
# the scraper's DRAW_PLAY_CODE (love23-scraper/helper.py).
DRAW_PLAY_CODE = 6

BET_TYPE_CODES = {
    ("spread", "visitor"):    0,
    ("spread", "home"):       1,
    ("total", "over"):        2,
    ("total", "under"):       3,
    ("moneyline", "visitor"): 4,
    ("moneyline", "home"):    5,
    ("moneyline", "draw"):    DRAW_PLAY_CODE,
}


def get_bet_type_code(bet_type, team):
    team = team.lower() if team else ""
    if bet_type == "total":
        if team in ("over", "visitor"):
            return BET_TYPE_CODES.get(("total", "over"), 2)
        return BET_TYPE_CODES.get(("total", "under"), 3)
    if bet_type == "moneyline" and team == "draw":
        return BET_TYPE_CODES.get(("moneyline", "draw"), DRAW_PLAY_CODE)
    return BET_TYPE_CODES.get((bet_type, team), 0)


# ═══════════════════════════════════════════════════════════════
#  PAYLOAD BUILDERS
# ═══════════════════════════════════════════════════════════════

def build_compile_payload(game, bet_to_place, actual_handicap, actual_odds, bet_type, team):
    """Build payload for /v1/wagers/0/compile."""
    game_id = game.get("id", 0)
    initial_base = actual_handicap if actual_handicap else 0
    initial_price = int(actual_odds) if actual_odds else 0
    type_code = get_bet_type_code(bet_type, team)
    bet_id = f"{game_id}_{type_code}_{initial_base}_{initial_price}"

    return {
        "BetType": 0,
        "AmountType": 0,
        "Amount": bet_to_place["amount"],
        "TeaserBuy": 0,
        "Id": 0,
        "SlotId": 0,
        "OpenSlots": 0,
        "UseFreePlay": False,
        "Bets": [{
            "Id": bet_id,
            "InitialPrice": initial_price,
            "InitialBase": initial_base,
            "BidPrice": initial_price,
            "BidBase": 0,
        }],
    }


def build_send_payload(game, bet_to_place, actual_handicap, actual_odds, bet_type, team):
    """Build payload for /v1/wagers/0/send (same as compile + Amount per bet)."""
    game_id = game.get("id", 0)
    initial_base = actual_handicap if actual_handicap else 0
    initial_price = int(actual_odds) if actual_odds else 0
    type_code = get_bet_type_code(bet_type, team)
    bet_id = f"{game_id}_{type_code}_{initial_base}_{initial_price}"

    return {
        "BetType": 0,
        "AmountType": 0,
        "Amount": bet_to_place["amount"],
        "TeaserBuy": 0,
        "Id": 0,
        "SlotId": 0,
        "OpenSlots": 0,
        "UseFreePlay": False,
        "Bets": [{
            "Id": bet_id,
            "Amount": bet_to_place["amount"],
            "InitialPrice": initial_price,
            "InitialBase": initial_base,
            "BidPrice": initial_price,
            "BidBase": 0,
        }],
    }


# ═══════════════════════════════════════════════════════════════
#  PLACED-RISK LEDGER  (per game market, this process only)
# ═══════════════════════════════════════════════════════════════

# The book caps cumulative action per game market ("Amount In Total Exceeded.
# Limit For This Game is 7500 USD."). Compile reports only the gross cap, never
# the remaining headroom, so the only way to size a limit retry is to remember
# our own fills. In-memory: after a container restart the ledger is empty and a
# cumulative-limit rejection falls back to no retry (previous behavior).
_placed_risk_lock = threading.Lock()
_placed_risk = {}  # (match_id, bet_type) -> {"risk": float, "ts": float}
_PLACED_RISK_TTL_S = 24 * 3600

# Don't bother re-sending when the remaining headroom is dust.
MIN_LIMIT_RETRY_AMOUNT = 1.0


def _record_placed_risk(match_id, bet_type, risk):
    try:
        risk = float(risk)
    except (TypeError, ValueError):
        return
    if not match_id or risk <= 0:
        return
    now = time.time()
    key = (str(match_id), str(bet_type or "").lower())
    with _placed_risk_lock:
        for k in [k for k, v in _placed_risk.items() if now - v["ts"] > _PLACED_RISK_TTL_S]:
            del _placed_risk[k]
        entry = _placed_risk.setdefault(key, {"risk": 0.0, "ts": now})
        entry["risk"] += risk
        entry["ts"] = now


def _get_placed_risk(match_id, bet_type):
    key = (str(match_id), str(bet_type or "").lower())
    with _placed_risk_lock:
        entry = _placed_risk.get(key)
        return entry["risk"] if entry else 0.0


def _is_cumulative_limit_error(error_msg):
    """Cumulative game-market cap vs a plain single-wager max. For these, the
    extracted limit counts everything already placed on the market, not just
    this wager. Known phrasings:
      - "Amount In Total Exceeded. Limit For This Game is 7500 USD."
      - "Max Wager Online Exceeded. Your Current Wager Limit is 10000 USD."
        (2026-08-31 METS@RAYS ML: $8,941 rejected with $1,626 already on the
        line — the stated 10000 counted prior wagers, so it read as a
        per-wager cap bigger than the request and no resized retry fired.)"""
    if not error_msg:
        return False
    msg = str(error_msg).lower()
    return "exceeded" in msg and (
        "amount in" in msg or "for this game" in msg
        or "max wager online" in msg or "current wager limit" in msg
    )


# ═══════════════════════════════════════════════════════════════
#  PLACE BET  (3-step: compile → send → readback)
# ═══════════════════════════════════════════════════════════════

def place_bet(game, bet_to_place, attempt=1, max_attempts=3,
              start_time=None, is_aggregator_bet=False, retries_attempted=None):
    """
    Place a bet on Love23:
      1. POST /v1/wagers/0/compile → validate
      2. POST /v1/wagers/0/send   → place (get ticketId)
      3. GET  /v1/players/{ticketId}/readback → confirm
    """
    import session

    print(f"🎯 Placing bet (attempt {attempt}/{max_attempts}) (Love23) | Aggregator: {is_aggregator_bet}")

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

    rotation, actual_handicap, actual_odds = extract_line_data(game, bet_type, team)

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
    odds_changed = (expected_odds is not None and actual_odds is not None
                    and int(expected_odds) != int(actual_odds))

    if not odds_acceptable or not handicap_match:
        print(f"❌ Validation failed: Odds acceptable={odds_acceptable}, Handicap match={handicap_match}")
        return _fail(game, bet_to_place, "Odds/Handicap mismatch - bet not placed",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    if not rotation:
        return _fail(game, bet_to_place, f"No rotation found for {bet_type}/{team}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    compile_path = "/v1/wagers/0/compile"
    send_path = "/v1/wagers/0/send"

    compile_payload = build_compile_payload(game, bet_to_place, actual_handicap, actual_odds, bet_type, team)
    send_payload = build_send_payload(game, bet_to_place, actual_handicap, actual_odds, bet_type, team)

    print(f"📦 {bet_type} | rot:{rotation} | ${bet_to_place['amount']}")

    # ─────────────────────────────────────────────────────────
    #  STEP 1: Compile
    # ─────────────────────────────────────────────────────────
    try:
        with lock:
            compile_resp = wager_post(compile_path, payload=compile_payload, timeout=15)
            raw_response = compile_resp.text

        if compile_resp.status_code in (401, 403):
            raise RuntimeError(f"AUTH_EXPIRED: compile returned {compile_resp.status_code}")
        if compile_resp.status_code == 500:
            raise RuntimeError("SERVER_500: compile returned 500")
        if not raw_response.strip() or raw_response.strip()[0] not in ('{', '['):
            raise RuntimeError(f"Non-JSON compile response (HTTP {compile_resp.status_code}): {raw_response[:200]}")

    except RuntimeError as e:
        err = str(e)
        print(f"❌ Compile API failed: {err}")
        if attempt < max_attempts:
            return _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                                      start_time, is_aggregator_bet, retries_attempted=retries_attempted,
                                      trigger=f"Compile API: {err}")
        return _fail(game, bet_to_place, f"Compile error: {err}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)
    except Exception as e:
        print(f"❌ Compile API failed: {e}")
        return _fail(game, bet_to_place, f"Compile error: {e}",
                     expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)

    try:
        compile_response = json.loads(raw_response)

        # Check for error
        compile_msg = compile_response.get("msg")
        compile_bets = compile_response.get("bets", [])

        if compile_msg:
            print(f"❌ Compile error: {compile_msg}")
            return _fail(game, bet_to_place, f"Compile error: {compile_msg}",
                         expected_vs_actual, start_time, is_aggregator_bet, response=compile_response,
                         retries_attempted=retries_attempted)

        if not compile_bets:
            print("❌ Compile returned empty bets")
            if attempt < max_attempts:
                time.sleep(0.5)
                refreshed = _refresh_game(game, sport_name)
                if refreshed:
                    return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                                     start_time, is_aggregator_bet, retries_attempted=retries_attempted)
            return _fail(game, bet_to_place, "Compile returned empty bets",
                         expected_vs_actual, start_time, is_aggregator_bet, response=compile_response,
                         retries_attempted=retries_attempted)

        # Bet-level messages
        for b in compile_bets:
            bet_msg = b.get("msg")
            if bet_msg:
                print(f"⚠️ Bet-level message in compile: {bet_msg}")
                return _fail(game, bet_to_place, f"Compile bet error: {bet_msg}",
                             expected_vs_actual, start_time, is_aggregator_bet, response=compile_response,
                             retries_attempted=retries_attempted)

        bet_limit = compile_bets[0].get("limit", 0)
        if bet_limit and bet_to_place["amount"] > bet_limit:
            print(f"⚠️ Amount ${bet_to_place['amount']} exceeds limit ${bet_limit}")
        print(f"✅ Compile OK (limit: ${bet_limit}) — sending...")

        # ─────────────────────────────────────────────────────
        #  STEP 2: Send
        # ─────────────────────────────────────────────────────
        with lock:
            send_resp = wager_post(send_path, payload=send_payload, timeout=15)
            send_raw = send_resp.text

        if send_resp.status_code in (401, 403):
            raise RuntimeError(f"AUTH_EXPIRED: send returned {send_resp.status_code}")
        if not send_raw.strip() or send_raw.strip()[0] not in ('{', '['):
            raise RuntimeError(f"Non-JSON send response (HTTP {send_resp.status_code}): {send_raw[:200]}")

        send_response = json.loads(send_raw)
        ticket_id = send_response.get("ticketId")
        send_error = send_response.get("msg")

        # ── Max wager limit retry ──
        if send_error and not ticket_id:
            max_wager = extract_max_wager(send_error)
            if max_wager and max_wager > 0:
                # For a cumulative game-market cap, the max we can still get
                # down is the limit minus what we already have on this market.
                already_placed = 0.0
                retry_amount = max_wager
                if _is_cumulative_limit_error(send_error):
                    already_placed = _get_placed_risk(game.get("id"), bet_type)
                    retry_amount = round(max_wager - already_placed, 2)
                if MIN_LIMIT_RETRY_AMOUNT <= retry_amount < float(bet_to_place.get("amount", 0)):
                    result = _handle_max_wager_retry(
                        game, bet_to_place, retry_amount, send_path, actual_handicap,
                        actual_odds, bet_type, team, expected_vs_actual, compile_response,
                        start_time, is_aggregator_bet, attempt, session,
                        retries_attempted=retries_attempted,
                        stated_limit=max_wager, already_placed=already_placed,
                    )
                    if result is not None:
                        return result

            # ── Line changed retry ──
            # Sportsbook rejects because odds/line moved between compile and send.
            # Refetch the game, re-check tolerance vs ORIGINAL expected odds, and retry.
            if _is_line_changed_error(send_error) and attempt < max_attempts and not is_aggregator_bet:
                print(f"⚠️ Line changed on send (attempt {attempt}/{max_attempts}): {send_error}")
                print(f"   → Refetching game and re-checking tolerance vs expected {format_odds(expected_odds)}")
                report_log.emit("slow_step", kind="page_refresh",
                                trigger=f"Send: {send_error}",
                                attempt=attempt, max_attempts=max_attempts,
                                elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
                time.sleep(0.4)
                refreshed = _refresh_game(game, sport_name)
                if refreshed:
                    # Re-extract live odds from the refreshed game
                    _, new_handicap, new_odds = extract_line_data(refreshed, bet_type, team)
                    print(f"   → New live: handicap={new_handicap}, odds={format_odds(new_odds)}")

                    new_handicap_match = True if expected_handicap is None else (
                        abs(float(new_handicap) - float(expected_handicap)) < 0.01
                        if new_handicap is not None else False
                    )
                    new_odds_acceptable = _are_odds_acceptable(expected_odds, new_odds, is_aggregator_bet)

                    if new_handicap_match and new_odds_acceptable:
                        print(f"✅ New odds acceptable — retrying send (attempt {attempt + 1}/{max_attempts})")
                        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
                    else:
                        print(f"❌ New odds NOT acceptable (handicap_match={new_handicap_match}, "
                              f"odds_acceptable={new_odds_acceptable}) — will retry one more refetch if attempts left")
                        # Try once more on next attempt — odds may move back into tolerance
                        if attempt + 1 < max_attempts:
                            return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                                             start_time, is_aggregator_bet, retries_attempted=retries_attempted)
                        # Final attempt: report mismatch with the latest live odds
                        final_eva = {
                            "expected_odds": expected_odds,
                            "actual_odds": new_odds,
                            "expected_handicap": expected_handicap,
                            "actual_handicap": new_handicap,
                        }
                        return _fail(game, bet_to_place,
                                     f"Send error: {send_error} (line moved out of tolerance after {max_attempts} attempts)",
                                     final_eva, start_time, is_aggregator_bet, response=send_response,
                                     retries_attempted=retries_attempted)
                else:
                    print("⚠️ Could not refetch game for line-change retry")

            # Original failure
            return _fail(game, bet_to_place, f"Send error: {send_error}",
                         expected_vs_actual, start_time, is_aggregator_bet, response=send_response,
                         retries_attempted=retries_attempted)

        if not ticket_id:
            return _fail(game, bet_to_place, "No ticketId in send response",
                         expected_vs_actual, start_time, is_aggregator_bet, response=send_response,
                         retries_attempted=retries_attempted)

        # ─────────────────────────────────────────────────────
        #  STEP 3: Readback (non-fatal)
        # ─────────────────────────────────────────────────────
        readback_data = _do_readback(ticket_id, session)
        send_response["_readback"] = readback_data

        # ── SUCCESS ──
        rb_wagers = (readback_data or {}).get("wagers") or []
        placed_risk = rb_wagers[0].get("risk") if rb_wagers else None
        _record_placed_risk(game.get("id"), bet_type,
                            placed_risk if placed_risk is not None else bet_to_place.get("amount"))
        print(f"✅ Bet placed and confirmed! Ticket: {ticket_id}")
        result = {
            "success": True,
            "attempts": attempt,
            "ticket_id": str(ticket_id),
            "ticket_number": str(ticket_id),
            "compile_response": compile_response,
            "send_response": send_response,
            "readback": readback_data,
            "save_response": send_response,
        }
        time_taken = time.time() - start_time if start_time else None
        send_bet_success_notification(
            game, bet_to_place, send_response,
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
                                      trigger=f"Exception placing bet: {e}")
        return _fail(game, bet_to_place, str(e), expected_vs_actual, start_time, is_aggregator_bet,
                     retries_attempted=retries_attempted)


# ═══════════════════════════════════════════════════════════════
#  PRIVATE HELPERS
# ═══════════════════════════════════════════════════════════════

def _is_line_changed_error(error_msg):
    """Detect 'line changed' / price-moved style errors from the sportsbook."""
    if not error_msg:
        return False
    msg = str(error_msg).lower()
    keywords = (
        "line changed",
        "line has changed",
        "price changed",
        "price has changed",
        "odds changed",
        "odds have changed",
        "selection changed",
        "selections changed",
    )
    return any(k in msg for k in keywords)


def _are_odds_acceptable(expected, actual, is_aggregator):
    if expected is None or actual is None:
        return expected is None
    exp_val, act_val = int(expected), int(actual)
    if exp_val == act_val:
        return True
    if is_aggregator:
        print(f"🔆 Aggregator: exact match required. Expected {format_odds(exp_val)} got {format_odds(act_val)} — REJECTED")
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


def _refresh_game(game, sport_name):
    live_games = fetch_live_games(sport=sport_name)
    return live_games.get(str(game.get("id")))


def _relogin_and_retry(game, bet_to_place, sport_name, attempt, max_attempts,
                       start_time, is_aggregator_bet, retries_attempted=None,
                       trigger=""):
    print(f"🔄 Relogin and retry (attempt {attempt + 1}/{max_attempts})")
    report_log.emit("slow_step", kind="relogin", trigger=trigger,
                    attempt=attempt, max_attempts=max_attempts,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)
    relogin()
    time.sleep(1.5)
    refreshed = _refresh_game(game, sport_name)
    if refreshed:
        return place_bet(refreshed, bet_to_place, attempt + 1, max_attempts,
                         start_time, is_aggregator_bet, retries_attempted=retries_attempted)
    return _fail(game, bet_to_place, "Game not found after relogin", start_time=start_time,
                 is_aggregator_bet=is_aggregator_bet, retries_attempted=retries_attempted)


def _do_readback(ticket_id, session):
    """Readback is non-critical — never fails the bet."""
    readback_data = {}
    try:
        readback_path = f"/v1/players/{ticket_id}/readback"
        rb_resp = session.api.get(readback_path, timeout=10)
        if rb_resp.status_code == 200:
            readback_data = rb_resp.json()
            wagers = readback_data.get("wagers", [])
            if wagers:
                w = wagers[0]
                print(f"📋 Readback: Risk ${w.get('risk', '')} | Win ${w.get('toWin', '')} | {w.get('outcome', '')}")
        else:
            alt_path = f"/v1/wagers/{ticket_id}/readback"
            alt_resp = session.api.get(alt_path, timeout=10)
            if alt_resp.status_code == 200:
                readback_data = alt_resp.json()
                wagers = readback_data.get("wagers", [])
                if wagers:
                    w = wagers[0]
                    print(f"📋 Readback: Risk ${w.get('risk', '')} | Win ${w.get('toWin', '')} | {w.get('outcome', '')}")
    except Exception:
        pass
    return readback_data


def _handle_max_wager_retry(game, bet_to_place, retry_amount, send_path,
                            actual_handicap, actual_odds, bet_type, team,
                            expected_vs_actual, compile_response,
                            start_time, is_aggregator_bet, attempt, session,
                            retries_attempted=None, stated_limit=None,
                            already_placed=0):
    """
    Retry the send with reduced amount when a wager limit is hit. For a
    cumulative game-market cap, retry_amount is the remaining headroom
    (stated_limit − already_placed) rather than the stated limit itself.
    Returns result dict on success, None if retry also failed.
    """
    if stated_limit is None:
        stated_limit = retry_amount
    original_amount = bet_to_place.get("amount", 0)
    print(f"⚠️ Wager limit hit: ${original_amount} requested, limit ${stated_limit}"
          f"{f', already placed ${already_placed}' if already_placed else ''}."
          f" Retrying with ${retry_amount}...")
    report_log.emit("slow_step", kind="max_wager_limit_retry",
                    trigger=f"Max wager limit: ${stated_limit}", requested=original_amount,
                    limit=stated_limit, already_placed=already_placed,
                    retry_amount=retry_amount,
                    elapsed_so_far_s=round(time.time() - start_time, 3) if start_time else None)

    retry_bet = dict(bet_to_place, amount=retry_amount)
    retry_send_payload = build_send_payload(game, retry_bet, actual_handicap, actual_odds, bet_type, team)

    retry_start = time.time()
    with lock:
        retry_resp = wager_post(send_path, payload=retry_send_payload, timeout=15)
        retry_raw = retry_resp.text

    if retry_resp.status_code in (401, 403):
        print(f"❌ Max wager retry auth failed ({retry_resp.status_code})")
        return None

    if not retry_raw.strip() or retry_raw.strip()[0] not in ('{', '['):
        print("❌ Max wager retry got non-JSON response")
        return None

    retry_response = json.loads(retry_raw)
    retry_ticket = retry_response.get("ticketId")
    retry_error = retry_response.get("msg")

    if not retry_ticket or retry_error:
        print(f"❌ Max wager retry also failed: {retry_error}")
        return None

    retry_time = time.time() - start_time if start_time else None

    # Readback for retry
    readback = _do_readback(retry_ticket, session)
    retry_response["_readback"] = readback

    rb_wagers_led = (readback or {}).get("wagers") or []
    retry_risk = rb_wagers_led[0].get("risk") if rb_wagers_led else None
    _record_placed_risk(game.get("id"), bet_type,
                        retry_risk if retry_risk is not None else retry_amount)

    # Send notification
    visitor, home = get_team_names(game)
    match_id = game.get("id", "unknown")
    odds_str = _fmt_odds(bet_to_place.get("odds"))
    handicap_val = bet_to_place.get("handicap", "")
    bet_type_str = bet_to_place.get("type", "").upper()
    team_str = bet_to_place.get("team", "")

    if bet_type_str == "MONEYLINE":
        bet_info_str = f"{team_str} {odds_str} ${original_amount}"
    else:
        bet_info_str = f"{team_str} {handicap_val} {odds_str} ${original_amount}"

    first_time = time.time() - start_time - (time.time() - retry_start) if start_time else None

    msg = f"⚠️ <b>Bet made lower limit (L23)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {visitor} @ {home}\n"
    msg += f"Bet Type: {bet_type_str}\n"
    msg += f"Bet: {bet_info_str}\n"
    if first_time is not None:
        msg += f"⏱️ Time: {first_time:.2f}s\n"
    if expected_vs_actual:
        msg += (
            f"📊 Old Hcap: {expected_vs_actual.get('expected_handicap')} | "
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Hcap: {expected_vs_actual.get('actual_handicap')} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}\n"
        )
    if already_placed:
        msg += (f"game limit is {int(stated_limit)}, already placed ${already_placed} — "
                f"placed the bet with ${retry_amount}\n")
    else:
        msg += f"max wager limit is {int(retry_amount)} place the bet with {int(retry_amount)}\n"
    msg += f"🎫 Ticket: {retry_ticket}\n"

    rb_wagers = readback.get("wagers", [])
    if rb_wagers:
        msg += f"💰 Risk: ${rb_wagers[0].get('risk', '')} | Win: ${rb_wagers[0].get('toWin', '')}\n"
    if retry_time is not None:
        msg += f"⏱️ Time: {retry_time:.2f}s\n"

    if retries_attempted is not None:
        msg += f"🔁 Retried {retries_attempted}x"

    # A reduced bet where we placed far less than intended means most of the
    # action got missed. If the shortfall (intended − placed) tops $1,000, flag
    # it in the dedicated missed/failed-bet chat so the desk sees the gap.
    try:
        shortfall = float(original_amount) - float(retry_amount)
    except (TypeError, ValueError):
        shortfall = 0
    if shortfall > 1000:
        send_failed_bet_message(msg)
    else:
        send_telegram_message(msg)

    print(f"✅ Max wager retry succeeded! Ticket: {retry_ticket} (amount: ${retry_amount})")
    return {
        "success": True,
        "attempts": attempt,
        "ticket_id": str(retry_ticket),
        "ticket_number": str(retry_ticket),
        "compile_response": compile_response,
        "send_response": retry_response,
        "readback": readback,
        "save_response": retry_response,
        "max_wager_retry": True,
        "original_amount": original_amount,
        "retried_amount": retry_amount,
    }