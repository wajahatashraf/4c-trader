# main.py
# ─────────────────────────────────────────────────────────────
# Flask app — thin layer with endpoints only
# ─────────────────────────────────────────────────────────────

import time
import psutil
from flask import Flask, request, jsonify

import session
from bet_placer import place_bet
from game_matcher import match_game_with_retry, fetch_live_games
from monitors import *
from odds import format_odds
from session import create_new_driver
from telegram import *
from config import HEALTH_CHECK_INTERVAL

app = Flask(__name__)


# ═══════════════════════════════════════════════════════════════
#  PLACE BET ENDPOINT
# ═══════════════════════════════════════════════════════════════

@app.route("/api/place-bet-payload", methods=["POST"])
def api_place_bet():
    start_time = time.time()

    payload = request.json
    if not payload:
        return jsonify({"error": "No payload provided"}), 400

    # ── Idempotency check (before lock — fast reject) ──
    tx_id = payload.get("tx_id")
    if tx_id is not None and tx_id in session.already_processed_txids:
        print(f"⚠️ Duplicate tx_id rejected: {tx_id}")
        return jsonify({"success": False, "message": f"tx_id {tx_id} already processed"}), 200

    # ── Serialize: only one bet processed at a time ──
    with session.bet_lock:
        session.bet_in_progress = True
        try:
            game, mismatch = match_game_with_retry(payload)

            if not game:
                time_taken = time.time() - start_time
                return _handle_no_game(payload, mismatch, time_taken)

            is_aggregator = payload.get("is_aggregator_bet", False)
            result = place_bet(game, payload["bet_to_place"], start_time=start_time,
                               is_aggregator_bet=is_aggregator)
            time_taken = time.time() - start_time

            # Record successful tx_id
            if tx_id is not None and result.get("success") is True:
                session.already_processed_txids.insert(0, tx_id)
                session.already_processed_txids[:] = session.already_processed_txids[:250]
                print(f"✅ tx_id {tx_id} recorded as processed")

            # Check if odds changed
            odds_different = False
            new_odds = None
            bet_to_place = payload.get("bet_to_place", {})
            expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
            if expected_odds is not None and result.get("success"):
                save_resp = result.get("save_response", {})
                bets = save_resp.get("Bets", [])
                if bets:
                    bet_items = bets[0].get("BetItems", [])
                    if bet_items:
                        actual_odds = bet_items[0].get("Odds")
                        if actual_odds is not None and int(actual_odds) != int(expected_odds):
                            odds_different = True
                            new_odds = int(actual_odds)

            return jsonify({
                "is_game_matched": True,
                "bet_result": result,
                "oddsDifferent": odds_different,
                "newOdds": new_odds,
                "time_taken": round(time_taken, 2),
            })
        finally:
            session.bet_in_progress = False


def _handle_no_game(payload, mismatch, time_taken):
    """Handle the case where no matching game was found after retries."""
    match_id_val = payload.get("match_id")
    bet_to_place_info = payload.get("bet_to_place", {})

    is_odds_mismatch = mismatch and any(
        m.get("match_id") == match_id_val and "expected_odds" in m
        for m in mismatch
    )

    if is_odds_mismatch:
        m = next(m for m in mismatch if m.get("match_id") == match_id_val)
        teams = m.get("teams", [])
        matchup = " @ ".join(teams) if teams else payload.get("team_names", "Unknown Teams")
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
                f"❌ <b>BET FAILED - MISMATCH (Betwar)</b>\n"
                f"Match ID: {match_id_val}\n"
                f"Game: {matchup}\n"
                f"Bet Type: {bet_type_str}\n"
                f"Bet: {bet_info}\n"
                f"⏱️ Time: {time_taken:.2f}s\n"
                f"\n📊 <b>Mismatch:</b>\n"
                f"Old Handicap: {exp_hcap} | Old Odds: {exp_odds} | "
                f"New Handicap: {act_hcap} | New Odds: {act_odds}"
            )
            route_notification(msg, amount)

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
        send_no_game_notification(payload, mismatch, time_taken=time_taken)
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
                    "match_id": g["matchId"],
                    "teams": [s["name"] for s in g["sides"]],
                }
                for g in live_games.values()
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    return jsonify({
        "health_check_running": health_check_running,
        "last_check_time": last_health_check_time,
        "last_check_status": last_health_check_status,
        "check_interval_seconds": HEALTH_CHECK_INTERVAL,
        "driver_alive": session.driver is not None,
        "token_exists": session.current_token is not None,
    })


@app.route("/api/ram-status", methods=["GET"])
def api_ram_status():
    mem = psutil.virtual_memory()
    return jsonify({
        "ram_monitor_running": ram_monitor_running,
        "check_interval_seconds": RAM_CHECK_INTERVAL,
        "critical_threshold_percent": RAM_CRITICAL,
        "current_usage_percent": mem.percent,
        "used_mb": mem.used // 1024 // 1024,
        "total_mb": mem.total // 1024 // 1024,
        "available_mb": mem.available // 1024 // 1024,
        "last_check_time": last_ram_check_time,
        "last_action": last_ram_action,
    })


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "ok",
        "message": "Server is running ✅ (Real-time mode with background health check)",
        "current_token_exists": session.current_token is not None,
        "mode": "REAL-TIME with PROACTIVE SESSION KEEPER",
        "health_check_running": health_check_running,
        "health_check_interval": f"{HEALTH_CHECK_INTERVAL}s",
    })


# ═══════════════════════════════════════════════════════════════
#  START
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("🚀 Starting server in REAL-TIME mode with PROACTIVE SESSION KEEPER")
    create_new_driver()
    start_health_check()
    start_ram_monitor()
    app.run(host="0.0.0.0", port=5010)