# main.py
# ─────────────────────────────────────────────────────────────
# Flask app — thin layer with endpoints only
# ─────────────────────────────────────────────────────────────

import time

from flask import Flask, request, jsonify

import report_log
import session
from bet_placer import place_bet
from game_matcher import match_game_with_retry, fetch_live_games
from monitors import (
    start_health_check,
    start_ram_monitor,
    health_check_running,
    last_health_check_time,
    last_health_check_status,
)
from odds import format_odds, get_team_names
from telegram import send_failed_bet_message, send_no_game_notification, route_notification
from config import HEALTH_CHECK_INTERVAL
from scheduler import start_scheduler, _is_active_hours, _now_central, START_HOUR, STOP_HOUR

app = Flask(__name__)


def _calc_to_win(risk, american_odds):
    """to-win amount from the risk and the ACTUAL American odds we got on the book."""
    try:
        risk_f = float(risk)
        odds = int(float(american_odds))
    except (TypeError, ValueError):
        return None
    if odds > 0:
        return round(risk_f * (odds / 100), 2)
    if odds < 0:
        return round(risk_f * (100 / abs(odds)), 2)
    return round(risk_f, 2)


def _extract_tx_ids(payload):
    """Return the request's id-set as a deduplicated list of idempotency keys.

    id-set = ({tx_id} if tx_id truthy) ∪ (set(tx_ids) if tx_ids present),
    dropping any None/empty/blank entries.

    The singular ``tx_id`` is used by the 1x2 payload shape; the ``tx_ids``
    array is used by the legacy 2-way (moneyline/spread/total) shape, where the
    upstream pph queue may coalesce several partial fills (each with its own
    tx_id) of one resting order into a SINGLE layoff bet. ONE bet can therefore
    legitimately consume MULTIPLE tx_ids, all of which must be deduped/recorded.

    Reading only the singular key is what let betwar double-place 609516826
    (KC @ CLE total 7 -121, 2026-08-28): the first request carried
    tx_id="6a91dedb…" and filled, the resend 3s later carried the SAME id under
    tx_ids=["6a91dedb…"], read as None, and skipped the check entirely.

    Order-preserving (singular first, then array order) and deduplicated so the
    "first" id stays a stable representative for logging.
    """
    if not isinstance(payload, dict):
        return []

    ids = []
    seen = set()

    def _add(raw):
        if raw is None:
            return
        s = str(raw).strip()
        if not s or s in seen:
            return
        seen.add(s)
        ids.append(s)

    _add(payload.get("tx_id"))

    raw_tx_ids = payload.get("tx_ids")
    if isinstance(raw_tx_ids, (list, tuple, set)):
        for item in raw_tx_ids:
            _add(item)

    return ids


def _record_tx_ids(tx_ids):
    """Add every id in ``tx_ids`` to session.already_processed_txids, keeping it
    deduplicated and trimmed to the existing 250-cap (newest-first)."""
    for tid in tx_ids:
        if tid in session.already_processed_txids:
            continue
        session.already_processed_txids.insert(0, tid)
    session.already_processed_txids[:] = session.already_processed_txids[:250]


# ═══════════════════════════════════════════════════════════════
#  PLACE BET ENDPOINT
# ═══════════════════════════════════════════════════════════════

@app.route("/api/place-bet-payload", methods=["POST"])
def api_place_bet():
    start_time = time.time()
    req_id = report_log.new_request_id()

    # ── Schedule gate ──
    if not _is_active_hours():
        now_str = _now_central().strftime("%H:%M %Z")
        report_log.emit("bet_missed", req_id=req_id, reason="outside_hours",
                        elapsed_s=round(time.time() - start_time, 3))
        return jsonify({
            "success": False,
            "message": f"Server is outside active hours ({START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central). Current time: {now_str}",
        }), 503

    payload = request.json
    if not payload:
        return jsonify({"error": "No payload provided"}), 400

    # Normalize 3-way soccer ML payload aliases so the rest of the code only
    # ever sees bet_type=="moneyline". The seeder sends "moneyline" with
    # team="draw", but accept the 1X2 aliases defensively; from the bot's POV
    # it's the same bet_type with team="draw" as a third valid value.
    bet_to_place_in = payload.get("bet_to_place", {})
    if isinstance(bet_to_place_in, dict) and isinstance(bet_to_place_in.get("type"), str):
        _raw_type = bet_to_place_in["type"].strip().lower()
        if _raw_type in ("moneyline1x2", "moneyline_1x2", "moneyline-1x2", "moneyline_3way", "moneyline3way"):
            bet_to_place_in["type"] = "moneyline"

    # id-set spans BOTH payload shapes: the singular "tx_id" (1x2 shape) and the
    # "tx_ids" array (legacy 2-way shape, where one layoff bet may package
    # several partial-fill tx_ids). Dedup/record must use the full set; logging
    # keeps the first id as the representative.
    tx_ids = _extract_tx_ids(payload)
    tx_id = tx_ids[0] if tx_ids else None
    is_aggregator = payload.get("is_aggregator_bet", False)

    report_log.emit(
        "bet_requested",
        req_id=req_id,
        tx_id=tx_id,
        match_id=payload.get("match_id"),
        rotation=payload.get("rotation"),
        sport=bet_to_place_in.get("sport_name"),
        bet_type=bet_to_place_in.get("type"),
        team=bet_to_place_in.get("team"),
        amount=bet_to_place_in.get("amount"),
        odds=bet_to_place_in.get("odds") or bet_to_place_in.get("oddds"),
        handicap=bet_to_place_in.get("handicap"),
        is_aggregator=is_aggregator,
    )

    # ── Idempotency check ──
    # Any-overlap = duplicate: if ANY id in the set was already processed,
    # reject the whole request.
    dup_ids = [t for t in tx_ids if t in session.already_processed_txids]
    if dup_ids:
        print(f"⚠️ Duplicate tx_id rejected: {dup_ids}")
        report_log.emit("bet_missed", req_id=req_id, tx_id=tx_id, reason="duplicate_txid",
                        elapsed_s=round(time.time() - start_time, 3))
        return jsonify({"success": False, "message": f"tx_id {dup_ids[0]} already processed"}), 200

    session.bet_in_progress = True
    try:
        game, mismatch, attempts_made = match_game_with_retry(payload)

        if not game:
            time_taken = time.time() - start_time
            return _handle_no_game(payload, mismatch, time_taken, attempts_made, req_id=req_id)

        result = place_bet(game, payload["bet_to_place"], start_time=start_time,
                           is_aggregator_bet=is_aggregator, retries_attempted=attempts_made)
        time_taken = time.time() - start_time

        # Record every id the bet consumed
        if tx_ids and result.get("success") is True:
            _record_tx_ids(tx_ids)
            print(f"✅ tx_id(s) {tx_ids} recorded")

        # Check if odds changed
        odds_different = False
        new_odds = None
        bet_to_place_info = payload.get("bet_to_place", {})
        expected_odds = bet_to_place_info.get("odds") or bet_to_place_info.get("oddds")
        if expected_odds is not None and result.get("success"):
            send_resp = result.get("send_response", {})
            bets = send_resp.get("bets", [])
            if bets:
                bet_id_str = bets[0].get("id", "")
                parts = bet_id_str.split("_")
                if len(parts) >= 4:
                    try:
                        actual_placed = int(parts[3])
                        if actual_placed != int(expected_odds):
                            odds_different = True
                            new_odds = actual_placed
                    except ValueError:
                        pass

        visitor, home = get_team_names(game)
        matchup = f"{visitor} @ {home}".strip(" @")
        if result.get("success"):
            final_odds = new_odds if odds_different else expected_odds
            _wagers = (result.get("readback") or {}).get("wagers") or []
            actual_risk = _wagers[0].get("risk") if _wagers else None
            if actual_risk is None:
                actual_risk = bet_to_place_info.get("amount")
            to_win = _calc_to_win(actual_risk, final_odds)
            report_log.emit(
                "bet_placed",
                req_id=req_id,
                tx_id=tx_id,
                match_id=game.get("id"),
                matchup=matchup,
                bet_type=bet_to_place_info.get("type"),
                team=bet_to_place_info.get("team"),
                amount=bet_to_place_info.get("amount"),
                expected_odds=expected_odds,
                final_odds=final_odds,
                risk=actual_risk,
                to_win=to_win,
                handicap=bet_to_place_info.get("handicap"),
                ticket=result.get("ticket_number"),
                attempts=result.get("attempts", 1),
                elapsed_s=round(time_taken, 3),
            )
        else:
            report_log.emit(
                "bet_missed",
                req_id=req_id,
                tx_id=tx_id,
                match_id=game.get("id"),
                matchup=matchup,
                bet_type=bet_to_place_info.get("type"),
                team=bet_to_place_info.get("team"),
                amount=bet_to_place_info.get("amount"),
                expected_odds=expected_odds,
                reason="place_bet_failed",
                details=result.get("error", ""),
                elapsed_s=round(time_taken, 3),
            )

        return jsonify({
            "is_game_matched": True,
            "bet_result": result,
            "oddsDifferent": odds_different,
            "newOdds": new_odds,
            "time_taken": round(time_taken, 2),
        })
    finally:
        session.bet_in_progress = False


def _handle_no_game(payload, mismatch, time_taken, retries_attempted=None, req_id=None):
    """Handle no matching game after retries."""
    match_id_val = payload.get("match_id")
    bet_to_place_info = payload.get("bet_to_place", {})

    is_odds_mismatch = mismatch and any(
        m.get("match_id") == match_id_val and "expected_odds" in m
        for m in mismatch
    )

    if is_odds_mismatch:
        m = next(m for m in mismatch if m.get("match_id") == match_id_val)
        teams = m.get("teams", [])
        matchup = " @ ".join(str(t) for t in teams) if teams else payload.get("team_names", "Unknown Teams")
        exp_odds = format_odds(m.get("expected_odds", ""))
        act_odds = format_odds(m.get("actual_odds", ""))
        exp_hcap = m.get("expected_handicap", "")
        act_hcap = m.get("actual_handicap", "")
        bet_type_str = bet_to_place_info.get("type", "").upper()
        team_str = bet_to_place_info.get("team", "")
        amount = bet_to_place_info.get("amount", 0)
        handicap = bet_to_place_info.get("handicap", "")
        odds_str = format_odds(bet_to_place_info.get("odds") or bet_to_place_info.get("oddds", ""))

        if bet_type_str == "MONEYLINE":
            bet_info = f"{team_str} {odds_str} ${amount}"
        else:
            bet_info = f"{team_str} {handicap} {odds_str} ${amount}"

        if not payload.get("is_aggregator_bet", False):
            msg = (
                f"❌ <b>BET FAILED - MISMATCH (L23)</b>\n"
                f"Match ID: {match_id_val}\n"
                f"Game: {matchup}\n"
                f"Bet Type: {bet_type_str}\n"
                f"Bet: {bet_info}\n"
                f"⏱️ Time: {time_taken:.2f}s\n"
                f"\n📊 <b>Mismatch:</b>\n"
                f"Old Handicap: {exp_hcap} | Old Odds: {exp_odds} | "
                f"New Handicap: {act_hcap} | New Odds: {act_odds}"
            )
            if retries_attempted is not None:
                msg += f"\n🔁 Retried {retries_attempted}x"
            route_notification(msg, amount)

        report_log.emit(
            "bet_missed",
            req_id=req_id,
            tx_id=(_extract_tx_ids(payload) or [None])[0],
            match_id=match_id_val,
            matchup=matchup,
            bet_type=bet_to_place_info.get("type"),
            team=bet_to_place_info.get("team"),
            amount=amount,
            reason="odds_mismatch",
            expected_odds=m.get("expected_odds"),
            actual_odds=m.get("actual_odds"),
            expected_handicap=m.get("expected_handicap"),
            actual_handicap=m.get("actual_handicap"),
            retries=retries_attempted,
            is_aggregator=payload.get("is_aggregator_bet", False),
            elapsed_s=round(time_taken, 3),
        )

        return jsonify({
            "is_game_matched": True,
            "success": False,
            "message": "Odds worsened - bet not placed",
            "mismatch": mismatch[:3],
            "oddsDifferent": True,
            "newOdds": int(m.get("actual_odds")) if m.get("actual_odds") is not None else None,
            "time_taken": round(time_taken, 2),
        }), 200
    else:
        send_no_game_notification(payload, mismatch, time_taken=time_taken, retries_attempted=retries_attempted)
        report_log.emit(
            "bet_missed",
            req_id=req_id,
            tx_id=(_extract_tx_ids(payload) or [None])[0],
            match_id=payload.get("match_id"),
            rotation=payload.get("rotation"),
            bet_type=bet_to_place_info.get("type"),
            team=bet_to_place_info.get("team"),
            amount=bet_to_place_info.get("amount"),
            reason="no_game",
            retries=retries_attempted,
            is_aggregator=payload.get("is_aggregator_bet", False),
            elapsed_s=round(time_taken, 3),
        )
        return jsonify({
            "is_game_matched": False,
            "success": False,
            "message": "No matching game found after retries",
            "mismatch": mismatch[:3] if mismatch else [],
            "oddsDifferent": False,
            "newOdds": None,
            "time_taken": round(time_taken, 2),
        }), 404


# ═══════════════════════════════════════════════════════════════
#  OTHER ENDPOINTS
# ═══════════════════════════════════════════════════════════════

@app.route("/api/live-games", methods=["GET"])
def api_live_games():
    try:
        sport_name = request.args.get("sport", "").upper() or None
        live_games = fetch_live_games(sport=sport_name)
        return jsonify({
            "count": len(live_games),
            "games": [
                {
                    "gameId": g_id,
                    "visitor": g.get("vtm", ""),
                    "home": g.get("htm", ""),
                    "rotation": g.get("rot"),
                    "total": g.get("ou"),
                }
                for g_id, g in live_games.items()
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "health_check_running": health_check_running,
        "last_check_time": last_health_check_time,
        "last_check_status": last_health_check_status,
        "check_interval_seconds": HEALTH_CHECK_INTERVAL,
        "session_alive": session.api is not None and session.api.is_authenticated(),
        "token_exists": session.api is not None and session.api.access_token is not None,
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


@app.route("/", methods=["GET"])
def home():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "status": "ok",
        "message": "Love23 Betting Server ✅",
        "token_exists": session.api is not None and session.api.access_token is not None,
        "health_check_running": health_check_running,
        "health_check_interval": f"{HEALTH_CHECK_INTERVAL}s",
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


# ═══════════════════════════════════════════════════════════════
#  START
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("🚀 Starting Love23 betting server")
    # Scheduler handles login/logout — do NOT call create_api_client() here
    start_scheduler()
    # RAM monitor runs independently of active hours
    start_ram_monitor()
    app.run(host="0.0.0.0", port=5013)