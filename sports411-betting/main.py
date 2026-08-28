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
from scheduler import start_scheduler, _is_active_hours, _now_central, START_HOUR, STOP_HOUR

app = Flask(__name__)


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

    # Normalize 3-way soccer ML aliases so the rest of the code only ever sees
    # bet_type=="moneyline" with team="draw" as a third valid value (same
    # convention as the bone/paradise bots).
    bet_to_place = payload.get("bet_to_place")
    if isinstance(bet_to_place, dict) and isinstance(bet_to_place.get("type"), str):
        _raw_type = bet_to_place["type"].strip().lower()
        if _raw_type in ("moneyline1x2", "moneyline_1x2", "moneyline-1x2", "moneyline_3way", "moneyline3way"):
            bet_to_place["type"] = "moneyline"

    # ── Idempotency check (before lock — fast reject) ──
    # id-set spans BOTH payload shapes: the singular "tx_id" (1x2 shape) and the
    # "tx_ids" array (legacy 2-way shape, where one layoff bet may package
    # several partial-fill tx_ids). Dedup/record must use the full set; logging
    # keeps the first id as the representative.
    tx_ids = _extract_tx_ids(payload)
    tx_id = tx_ids[0] if tx_ids else None
    # Any-overlap = duplicate: if ANY id in the set was already processed,
    # reject the whole request.
    dup_ids = [t for t in tx_ids if t in session.already_processed_txids]
    if dup_ids:
        print(f"⚠️ Duplicate tx_id rejected: {dup_ids}")
        return jsonify({"success": False, "message": f"tx_id {dup_ids[0]} already processed"}), 200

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

            # Record every id the bet consumed
            if tx_ids and result.get("success") is True:
                _record_tx_ids(tx_ids)
                print(f"✅ tx_id(s) {tx_ids} recorded as processed")

            # Check if odds changed
            odds_different = False
            new_odds = None
            bet_to_place = payload.get("bet_to_place", {})
            expected_odds = bet_to_place.get("odds") or bet_to_place.get("oddds")
            if expected_odds is not None and result.get("success"):
                resp = result.get("response", {})
                wagers = resp.get("Wagers", [])
                # Sports411 doesn't return new odds in the wager response;
                # odds change detection is handled upstream in bet_placer validation
                pass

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
    payload_uuid = payload.get("uuid")
    bet_to_place_info = payload.get("bet_to_place", {})

    # Find the odds-mismatch entry — could be keyed by match_id or uuid
    odds_mismatch_entry = None
    if mismatch:
        for m in mismatch:
            if "expected_odds" not in m:
                continue
            m_id = m.get("match_id")
            m_uuid = m.get("uuid")
            if m_id and match_id_val is not None and m_id == str(match_id_val):
                odds_mismatch_entry = m
                break
            if m_uuid and payload_uuid and m_uuid == payload_uuid.strip().upper():
                odds_mismatch_entry = m
                break

    # Display identifier for notifications
    display_id = match_id_val or payload_uuid or "unknown"

    if odds_mismatch_entry:
        m = odds_mismatch_entry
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
                f"❌ <b>BET FAILED - MISMATCH (Sports411)</b>\n"
                f"Match ID: {display_id}\n"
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
        live_games, _ = fetch_live_games(sport=sport_name)
        return jsonify({
            "count": len(live_games),
            "games": [
                {
                    "match_id": idgm,
                    "teams": [g.get("vtm", ""), g.get("htm", "")],
                    "date": g.get("gmdt", ""),
                    "time": g.get("gmtm", ""),
                }
                for idgm, g in live_games.items()
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/matched-games", methods=["GET"])
def api_matched_games():
    """
    Match Sports411 schedule games to 4Casters games by team + start time.
    Query param: ?league=MLB (or WORLD-CUP). Omit to do both. Read-only.
    """
    from fourc_games import fetch_fourcaster_games
    from matcher import match_games, tolerance_for

    requested = request.args.get("league", "").upper()
    leagues = [requested] if requested else ["MLB", "WORLD-CUP"]

    out = {}
    for lg in leagues:
        try:
            s411_games, _ = fetch_live_games(sport=lg)
            fourc_games = fetch_fourcaster_games(lg)
            matched, s411_unmatched, fourc_unmatched = match_games(
                list(s411_games.values()), fourc_games, tolerance_minutes=tolerance_for(lg)
            )
            out[lg] = {
                "tolerance_minutes": tolerance_for(lg),
                "counts": {
                    "sports411": len(s411_games),
                    "fourcaster": len(fourc_games),
                    "matched": len(matched),
                    "sports411_unmatched": len(s411_unmatched),
                    "fourcaster_unmatched": len(fourc_unmatched),
                },
                "matched": matched,
                "sports411_unmatched": s411_unmatched,
                "fourcaster_unmatched": fourc_unmatched,
            }
        except Exception as e:
            out[lg] = {"error": str(e)}

    return jsonify(out)


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "health_check_running": health_check_running,
        "last_check_time": last_health_check_time,
        "last_check_status": last_health_check_status,
        "check_interval_seconds": HEALTH_CHECK_INTERVAL,
        "driver_alive": session.driver is not None,
        "user_id": session.extracted_user_id or "from_config",
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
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
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "status": "ok",
        "message": "Sports411 Betting Server is running ✅",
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
    print("🚀 Starting Sports411 betting server")
    # Scheduler handles driver start/stop — do NOT call create_new_driver() here
    start_scheduler()
    # RAM monitor runs independently of active hours
    start_ram_monitor()
    app.run(host="0.0.0.0", port=5013)