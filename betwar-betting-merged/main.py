# main.py
# ─────────────────────────────────────────────────────────────
# Flask app — thin layer with endpoints only
# ─────────────────────────────────────────────────────────────

import time

from flask import Flask, request, jsonify
import report_log
import session
from bet_placer import place_bet
from game_matcher import match_game_with_retry
# The star import binds a COPY of monitors' globals at import time, so the
# health-status endpoints must read them through the module handle — otherwise
# they report the boot-time values forever (health_check_running always False).
import monitors
from monitors import *
import odds_publisher
from config import ODDS_PUBLISHER_ENABLED
from game_matcher import fetch_live_games
from odds import format_odds, get_team_names
from session import create_new_driver
from telegram import *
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

    Reading only the singular key is what let 609516826 (KC @ CLE total 7 -121,
    2026-08-28) through twice: the first request carried tx_id="6a91dedb…" and
    filled on ticket 609583494, the resend 3s later carried the SAME id under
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

    # id-set spans BOTH payload shapes: the singular "tx_id" (1x2 shape) and the
    # "tx_ids" array (legacy 2-way shape, where one layoff bet may package
    # several partial-fill tx_ids). Dedup/record must use the full set; logging
    # keeps the first id as the representative.
    tx_ids = _extract_tx_ids(payload)
    tx_id = tx_ids[0] if tx_ids else None
    bet_to_place = payload.get("bet_to_place", {})
    is_aggregator = payload.get("is_aggregator_bet", False)

    # Normalize 3-way soccer ML payload aliases so the rest of the code only
    # ever sees bet_type=="moneyline". The seeder may emit "moneyline1x2"
    # (or "moneyline_3way") to flag the 1X2 market; from the bot's POV it's
    # the same bet_type just with team="draw" as a third valid value.
    if isinstance(bet_to_place.get("type"), str):
        _raw_type = bet_to_place["type"].strip().lower()
        if _raw_type in ("moneyline1x2", "moneyline_1x2", "moneyline-1x2", "moneyline_3way", "moneyline3way"):
            bet_to_place["type"] = "moneyline"

    report_log.emit(
        "bet_requested",
        req_id=req_id,
        tx_id=tx_id,
        match_id=payload.get("match_id"),
        rotation=payload.get("rotation"),
        sport=bet_to_place.get("sport_name"),
        bet_type=bet_to_place.get("type"),
        team=bet_to_place.get("team"),
        amount=bet_to_place.get("amount"),
        odds=bet_to_place.get("odds") or bet_to_place.get("oddds"),
        handicap=bet_to_place.get("handicap"),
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

    # ── Chrome readiness check ──
    if session.driver is None or session.relogin_in_progress:
        session.queue_bet(payload)
        print(f"📥 Chrome not ready — bet queued (tx_id={tx_id})")
        report_log.emit("bet_missed", req_id=req_id, tx_id=tx_id, reason="queued",
                        elapsed_s=round(time.time() - start_time, 3))
        return jsonify({
            "success": False,
            "queued": True,
            "message": "Chrome is restarting. Bet queued and will be placed automatically when Chrome recovers.",
            "tx_id": tx_id,
        }), 202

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

        # Team names live in ts[0]/ts[1] on this platform (bone's Team1ID/t1n/visitor
        # keys never exist here, which left `matchup` empty in every report_log event).
        visitor_name, home_name = get_team_names(game)
        matchup = f"{visitor_name} @ {home_name}".strip(" @")
        match_id_out = game.get("GameNum") or game.get("gn") or payload.get("match_id")

        if result.get("success"):
            final_odds = new_odds if odds_different else expected_odds
            _done_bets = (result.get("save_response") or {}).get("Bets") or []
            actual_risk = _done_bets[0].get("Risk") if _done_bets else None
            if actual_risk is None:
                actual_risk = bet_to_place.get("amount")
            to_win = _calc_to_win(actual_risk, final_odds)
            report_log.emit(
                "bet_placed",
                req_id=req_id,
                tx_id=tx_id,
                match_id=match_id_out,
                matchup=matchup,
                bet_type=bet_to_place.get("type"),
                team=bet_to_place.get("team"),
                amount=bet_to_place.get("amount"),
                expected_odds=expected_odds,
                final_odds=final_odds,
                risk=actual_risk,
                to_win=to_win,
                handicap=bet_to_place.get("handicap"),
                ticket=result.get("ticket_number"),
                attempts=result.get("attempts", 1),
                elapsed_s=round(time_taken, 3),
            )
        else:
            report_log.emit(
                "bet_missed",
                req_id=req_id,
                tx_id=tx_id,
                match_id=match_id_out,
                matchup=matchup,
                bet_type=bet_to_place.get("type"),
                team=bet_to_place.get("team"),
                amount=bet_to_place.get("amount"),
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


def _is_odds_mismatch_entry(m):
    # An odds-mismatch entry carries expected_odds and is not the "not found" sentinel
    # (which has an "error" key). Detecting by structure rather than match_id avoids
    # the rotation-vs-match_id false negative when payloads identify games by rotation.
    return isinstance(m, dict) and "expected_odds" in m and "error" not in m


def _handle_no_game(payload, mismatch, time_taken, retries_attempted=None, req_id=None):
    """Handle the case where no matching game was found after retries."""
    bet_to_place_info = payload.get("bet_to_place", {})

    is_odds_mismatch = bool(mismatch) and any(_is_odds_mismatch_entry(m) for m in mismatch)

    if is_odds_mismatch:
        m = next(m for m in mismatch if _is_odds_mismatch_entry(m))
        matched_id = m.get("match_id", payload.get("match_id", "unknown"))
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
                f"Match ID: {matched_id}\n"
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
            match_id=matched_id,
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
                    "gn": g_id,
                    "name": g.get("n", ""),
                    "teams": [t.get("n", "") for t in g.get("ts", [])],
                }
                for g_id, g in live_games.items()
            ],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/debug-schedules", methods=["GET"])
def api_debug_schedules():
    """Probe Betwar's schedules API for an arbitrary IdSport so we can
    discover soccer sport IDs and inspect the full game structure (e.g. where
    the 1X2 draw moneyline lives in the `ts` array, and whether `gn` matches
    the seeder's EventId).

    Examples:
      /api/debug-schedules?idSport=998
      /api/debug-schedules?idSport=998&period=0
    """
    import json as _json

    from browser import timed_call_api
    from config import SCHEDULES_URL

    try:
        id_sport_raw = request.args.get("idSport", "")
        period = int(request.args.get("period", 0))
        id_sport = int(id_sport_raw) if id_sport_raw.isdigit() else id_sport_raw
        if id_sport == "":
            return jsonify({"error": "idSport query param required"}), 400

        api_payload = [{"IdSport": id_sport, "Period": period}]
        with session.lock:
            _, raw, dur = timed_call_api(
                session.driver, session.current_token, SCHEDULES_URL, api_payload
            )

        try:
            parsed = _json.loads(raw)
        except Exception as parse_err:
            return jsonify({
                "idSport": id_sport,
                "period": period,
                "duration_s": round(dur, 3),
                "raw_preview": raw[:2000] if isinstance(raw, str) else str(raw)[:2000],
                "parse_error": str(parse_err),
            }), 200

        leagues = []
        first_game_full = None
        game_count = 0
        if isinstance(parsed, list):
            for sport_block in parsed:
                sc = sport_block.get("sc", {})
                leagues.append(sc.get("l", "unknown"))
                for schedule in sc.get("schl", []):
                    for game in schedule.get("g", []):
                        game_count += 1
                        if first_game_full is None:
                            first_game_full = game

        return jsonify({
            "idSport": id_sport,
            "period": period,
            "duration_s": round(dur, 3),
            "leagues": leagues,
            "game_count": game_count,
            "first_game_gn": (first_game_full or {}).get("gn"),
            "first_game_team_count": len((first_game_full or {}).get("ts", [])),
            "first_game_team_names": [
                t.get("n", "") for t in (first_game_full or {}).get("ts", [])
            ],
            "first_game_full": first_game_full,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/health-status", methods=["GET"])
def api_health_status():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "health_check_running": monitors.health_check_running,
        "last_check_time": monitors.last_health_check_time,
        "last_check_status": monitors.last_health_check_status,
        "check_interval_seconds": HEALTH_CHECK_INTERVAL,
        "driver_alive": session.driver is not None,
        "token_exists": session.current_token is not None,
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


@app.route("/api/odds-status", methods=["GET"])
def api_odds_status():
    """
    Publisher health: is the odds creator actually posting to saveLine?

    `total_posted` climbing is the single check that the BETWAR odds pipeline
    is alive; a stale `last_poll_age_s` with a live driver means the loop is
    wedged.
    """
    return jsonify(odds_publisher.status())


@app.route("/", methods=["GET"])
def home():
    now_str = _now_central().strftime("%H:%M %Z")
    return jsonify({
        "status": "ok",
        "message": "Betwar Server ✅",
        "token_exists": session.current_token is not None,
        "health_check_running": monitors.health_check_running,
        "health_check_interval": f"{HEALTH_CHECK_INTERVAL}s",
        "active_hours": f"{START_HOUR:02d}:00–{STOP_HOUR:02d}:00 Central",
        "server_active": _is_active_hours(),
        "current_time_central": now_str,
    })


# ═══════════════════════════════════════════════════════════════
#  START
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("🚀 Starting Betwar server")
    # Scheduler handles driver start/stop — do NOT call create_new_driver() here
    start_scheduler()
    # RAM monitor runs independently of active hours
    start_ram_monitor()
    # Odds creator: publishes BETWAR lines to core-api saveLine. It idles
    # whenever the scheduler has parked the driver, so starting it here is
    # safe regardless of the hour.
    if ODDS_PUBLISHER_ENABLED:
        odds_publisher.start_odds_publisher()
    else:
        print("⏸️ Odds publisher disabled (ODDS_PUBLISHER_ENABLED=false)")
    app.run(host="0.0.0.0", port=5010)