# main.py
# Bet endpoints + background scraper.
# Health check removed; scraper runs in background using shared driver.

import time
import psutil
from flask import Flask, request, jsonify

import session
from bet_placer import place_bet
from game_matcher import match_game_with_retry, fetch_live_games
from monitors import (start_ram_monitor, ram_monitor_running,
                      last_ram_check_time, last_ram_action,
                      RAM_CHECK_INTERVAL, RAM_CRITICAL)
from odds import format_odds
from session import create_new_driver
from telegram import *
from scraper import start_scraper, scraper_running
from scheduler import start_scheduler, _is_active_hours, _now_central, START_HOUR, STOP_HOUR

app = Flask(__name__)


@app.route("/api/place-bet-payload", methods=["POST"])
def api_place_bet():
    # ── Schedule gate ──
    if not _is_active_hours():
        now_str = _now_central().strftime("%H:%M %Z")
        return jsonify({
            "success": False,
            "message": f"Server is outside active hours ({START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central). Current time: {now_str}",
        }), 503

    start_time = time.time()
    payload = request.json
    if not payload:
        return jsonify({"error": "No payload provided"}), 400

    bet_to_place = payload.get("bet_to_place", {}) or {}
    tx_id = payload.get("tx_id")
    print(
        f"📥 Bet request: sport={bet_to_place.get('sport_name')} "
        f"type={bet_to_place.get('type')} team={bet_to_place.get('team')} "
        f"amount=${bet_to_place.get('amount')} "
        f"odds={bet_to_place.get('odds') or bet_to_place.get('oddds')} "
        f"handicap={bet_to_place.get('handicap')} "
        f"match_id={payload.get('match_id')} tx_id={tx_id} "
        f"agg={payload.get('is_aggregator_bet', False)}"
    )

    if tx_id is not None and tx_id in session.already_processed_txids:
        print(f"⏭️  Duplicate tx_id {tx_id} — already processed, returning 200")
        return jsonify({"success": False, "message": f"tx_id {tx_id} already processed"}), 200

    with session.bet_lock:
        session.bet_in_progress = True
        try:
            game, mismatch = match_game_with_retry(payload)
            if not game:
                return _handle_no_game(payload, mismatch, time.time() - start_time)

            is_aggregator = payload.get("is_aggregator_bet", False)
            result = place_bet(game, payload["bet_to_place"], start_time=start_time,
                               is_aggregator_bet=is_aggregator)
            time_taken = time.time() - start_time

            if tx_id is not None and result.get("success") is True:
                session.already_processed_txids.insert(0, tx_id)
                session.already_processed_txids[:] = session.already_processed_txids[:250]

            odds_different = False
            new_odds = None
            bet_to_place = payload.get("bet_to_place", {})
            expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
            if expected_odds is not None and result.get("success"):
                bets = result.get("save_response", {}).get("Bets", [])
                if bets and bets[0].get("BetItems"):
                    actual = bets[0]["BetItems"][0].get("Odds")
                    if actual is not None and int(actual) != int(expected_odds):
                        odds_different = True
                        new_odds = int(actual)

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
    match_id_val = payload.get("match_id")
    bet_to_place_info = payload.get("bet_to_place", {})
    is_odds_mismatch = mismatch and any(
        m.get("match_id") == match_id_val and "expected_odds" in m for m in mismatch
    )
    if is_odds_mismatch:
        m = next(m for m in mismatch if m.get("match_id") == match_id_val)
        teams = m.get("teams", [])
        matchup = " @ ".join(teams) if teams else payload.get("team_names", "Unknown Teams")
        exp_odds = format_odds(m.get("expected_odds", ""))
        act_odds = format_odds(m.get("actual_odds", ""))
        bet_type_str = bet_to_place_info.get("type", "").upper()
        team_str = bet_to_place_info.get("team", "")
        amount = bet_to_place_info.get("amount", 0)
        handicap = bet_to_place_info.get("handicap", "")
        odds_str = format_odds(bet_to_place_info.get("odds") or bet_to_place_info.get("oddds", ""))
        bet_info = f"{team_str} {odds_str} ${amount}" if bet_type_str == "MONEYLINE" \
            else f"{team_str} {handicap} {odds_str} ${amount}"
        if not payload.get("is_aggregator_bet", False):
            msg = (f"❌ <b>BET FAILED - MISMATCH (Betwar)</b>\nMatch ID: {match_id_val}\n"
                   f"Game: {matchup}\nBet Type: {bet_type_str}\nBet: {bet_info}\n"
                   f"⏱️ Time: {time_taken:.2f}s\n\n📊 <b>Mismatch:</b>\n"
                   f"Old Handicap: {m.get('expected_handicap','')} | Old Odds: {exp_odds} | "
                   f"New Handicap: {m.get('actual_handicap','')} | New Odds: {act_odds}")
            route_notification(msg, amount)
        return jsonify({
            "is_game_matched": True, "success": False,
            "message": "Odds worsened - bet not placed",
            "mismatch": mismatch[:3], "oddsDifferent": True,
            "newOdds": int(m.get("actual_odds")) if m.get("actual_odds") is not None else None,
            "time_taken": round(time_taken, 2),
        }), 200
    send_no_game_notification(payload, mismatch, time_taken=time_taken)
    return jsonify({
        "is_game_matched": False, "success": False,
        "message": "No matching game found after retries",
        "mismatch": mismatch[:3] if mismatch else [],
        "oddsDifferent": False, "newOdds": None,
        "time_taken": round(time_taken, 2),
    }), 404


@app.route("/api/live-games", methods=["GET"])
def api_live_games():
    try:
        sport_name = request.args.get("sport", "").upper() or None
        live_games = fetch_live_games(sport=sport_name)
        return jsonify({
            "count": len(live_games),
            "games": [{"match_id": g["matchId"], "teams": [s["name"] for s in g["sides"]]}
                      for g in live_games.values()],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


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


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "driver_alive": session.driver is not None,
        "token_exists": session.current_token is not None,
        "scraper_running": scraper_running,
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


@app.route("/", methods=["GET"])
def home():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "status": "ok",
        "message": "Betwar Server ✅ (bet server + background scraper)",
        "current_token_exists": session.current_token is not None,
        "scraper_running": scraper_running,
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


if __name__ == "__main__":
    print("🚀 Starting Betwar bet server + background scraper")
    # Scheduler handles driver + scraper start/stop — do NOT call them here
    start_scheduler()
    # RAM monitor runs independently of active hours
    start_ram_monitor()
    app.run(host="0.0.0.0", port=5010)
