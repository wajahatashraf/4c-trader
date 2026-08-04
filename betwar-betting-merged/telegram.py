# telegram.py
# ─────────────────────────────────────────────────────────────
# All Telegram notification functions
# ─────────────────────────────────────────────────────────────

import requests
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, FAILED_BET_CHAT_ID


# ═══════════════════════════════════════════════════════════════
#  CORE SENDERS
# ═══════════════════════════════════════════════════════════════

def send_telegram_message(message):
    """Send a message to the main Telegram chat."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ Telegram credentials not configured")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("✅ Telegram notification sent")
            return True
        print(f"⚠️ Telegram API error: {response.status_code} - {response.text}")
        return False
    except Exception as e:
        print(f"⚠️ Failed to send Telegram message: {e}")
        return False


def send_failed_bet_message(message):
    """Send a failed-bet notification to the dedicated chat."""
    if not TELEGRAM_BOT_TOKEN or not FAILED_BET_CHAT_ID:
        print("⚠️ Failed bet Telegram credentials not configured")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": FAILED_BET_CHAT_ID, "text": message, "parse_mode": "HTML"}

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("✅ Failed bet notification sent to dedicated chat")
            return True
        print(f"⚠️ Telegram API error (failed bet chat): {response.status_code} - {response.text}")
        return False
    except Exception as e:
        print(f"⚠️ Failed to send failed bet Telegram message: {e}")
        return False


def route_notification(message, amount):
    """Send to failed-bet chat if amount > 500, else main chat."""
    try:
        if float(amount) > 500:
            send_failed_bet_message(message)
        else:
            send_telegram_message(message)
    except (ValueError, TypeError):
        send_telegram_message(message)


# ═══════════════════════════════════════════════════════════════
#  BET NOTIFICATION FORMATTERS
# ═══════════════════════════════════════════════════════════════

def _fmt_odds(odds):
    """Format odds with + prefix for positive values."""
    if odds is None:
        return ""
    try:
        v = float(odds)
        return f"+{int(v)}" if v > 0 else str(int(v))
    except Exception:
        return str(odds)


def _get_team_names(game):
    """Get (visitor, home) team names from a game object."""
    ts = game.get("ts", [])
    visitor = ts[0].get("n", "") if len(ts) > 0 else ""
    home = ts[1].get("n", "") if len(ts) > 1 else ""
    return visitor, home


def send_bet_success_notification(game, bet_to_place, save_response,
                                  expected_vs_actual=None, time_taken=None,
                                  is_aggregator_bet=False, retries_attempted=None):
    visitor, home = _get_team_names(game)
    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds"))
    handicap = bet_to_place.get("handicap", "")
    match_id = game.get("gn", "unknown")

    tag = "🔆 " if is_aggregator_bet else ""
    msg = f"🎯 <b>{tag}BET PLACED (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {visitor} @ {home}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {team} {handicap} {odds} ${amount}\n"

    if expected_vs_actual:
        msg += (
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}\n"
        )

    ticket = save_response.get("TicketNumber")
    if ticket:
        msg += f"🎫 Ticket: {ticket}\n"

    bets = save_response.get("Bets", [])
    if bets:
        msg += f"💰 Risk: ${bets[0].get('Risk', '')} | Win: ${bets[0].get('Win', '')}\n"

    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s\n"

    if retries_attempted is not None:
        msg += f"🔁 Retried {retries_attempted}x"

    send_telegram_message(msg)


def send_bet_failure_notification(game, bet_to_place, error_details,
                                  expected_vs_actual=None, time_taken=None,
                                  is_aggregator_bet=False, retries_attempted=None):
    """Aggregator → skip; amount > 500 → failed-bet chat; else main chat."""
    if is_aggregator_bet:
        print("🔆 Aggregator bet failed — skipping failure notification")
        return

    visitor, home = _get_team_names(game)
    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds"))
    handicap = bet_to_place.get("handicap", "")
    match_id = game.get("gn", "unknown")

    msg = "❌ <b>BET FAILED (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {visitor} @ {home}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {team} {handicap} {odds} ${amount}\n"

    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s\n"

    if expected_vs_actual:
        msg += (
            f"\n📊 Old Hcap: {expected_vs_actual.get('expected_handicap')} | "
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Hcap: {expected_vs_actual.get('actual_handicap')} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}"
        )

    err_msg = error_details.get("error", "") if isinstance(error_details, dict) else str(error_details)
    if err_msg:
        msg += f"\n⚠️ {err_msg[:200]}"

    if retries_attempted is not None:
        msg += f"\n🔁 Retried {retries_attempted}x"

    route_notification(msg, amount)


def send_no_game_notification(payload, mismatch_data, time_taken=None,
                              retries_attempted=None):
    """Aggregator → skip; amount > 500 → failed-bet chat; else main chat."""
    if payload.get("is_aggregator_bet", False):
        print("🔆 Aggregator bet — no game found, skipping notification")
        return

    match_id = payload.get("match_id", "unknown")
    bet_to_place = payload.get("bet_to_place", {})
    team_names = payload.get("team_names", "Unknown Teams")
    amount = bet_to_place.get("amount", 0)

    msg = f"⚠️ <b>NO MATCH FOUND (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {team_names}\n"
    msg += (
        f"Bet: {bet_to_place.get('team', '')} "
        f"{bet_to_place.get('handicap', '')} "
        f"{_fmt_odds(bet_to_place.get('odds'))} ${amount}"
    )

    if time_taken is not None:
        msg += f"\n⏱️ Time: {time_taken:.2f}s"

    if retries_attempted is not None:
        reason = _extract_mismatch_reason(mismatch_data)
        if reason:
            msg += f"\n🔁 Retried {retries_attempted}x — {reason}"
        else:
            msg += f"\n🔁 Retried {retries_attempted}x"

    route_notification(msg, amount)


def send_amount_adjusted_notification(game, original_amount, retry_amount):
    visitor, home = _get_team_names(game)
    msg = (
        f"🔄 <b>AMOUNT ADJUSTED (Betwar)</b>\n"
        f"Match ID: {game.get('gn', 'unknown')}\n"
        f"Game: {visitor} @ {home}\n"
        f"Original Amount: <s>${original_amount}</s> → Min Wager: <b>${retry_amount}</b>\n"
        f"ℹ️ Bet was below minimum wager (${retry_amount}), automatically adjusted to ${retry_amount}"
    )
    send_telegram_message(msg)


def send_bet_lower_limit_notification(game, bet_to_place, save_response,
                                      original_amount, placed_amount, max_limit,
                                      expected_vs_actual=None, time_taken=None,
                                      retries_attempted=None):
    """Send notification when bet was placed at a lower amount due to account limit."""
    visitor, home = _get_team_names(game)
    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    odds = _fmt_odds(bet_to_place.get("odds"))
    handicap = bet_to_place.get("handicap", "")
    match_id = game.get("gn", "unknown")

    msg = f"⚠️ <b>Bet made lower limit (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {visitor} @ {home}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {team} {handicap} {odds} <s>${original_amount}</s>\n"

    if expected_vs_actual:
        msg += (
            f"📊 Old Hcap: {expected_vs_actual.get('expected_handicap')} | "
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Hcap: {expected_vs_actual.get('actual_handicap')} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}\n"
        )

    msg += f"max wager limit is {int(max_limit)} place the bet with {int(placed_amount)}\n"

    ticket = save_response.get("TicketNumber")
    if ticket:
        msg += f"🎫 Ticket: {ticket}\n"

    bets = save_response.get("Bets", [])
    if bets:
        msg += f"💰 Risk: ${bets[0].get('Risk', '')} | Win: ${bets[0].get('Win', '')}\n"

    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s\n"

    if retries_attempted is not None:
        msg += f"🔁 Retried {retries_attempted}x"

    # A reduced bet where we placed far less than intended means most of the
    # action got missed. If the shortfall (intended − placed) tops $1,000, flag
    # it in the dedicated missed/failed-bet chat so the desk sees the gap.
    try:
        shortfall = float(original_amount) - float(placed_amount)
    except (TypeError, ValueError):
        shortfall = 0
    if shortfall > 1000:
        send_failed_bet_message(msg)
    else:
        send_telegram_message(msg)


def _extract_mismatch_reason(mismatch_data):
    """Pull the actual API reason from mismatch data."""
    if not mismatch_data:
        return ""
    for m in mismatch_data:
        if not isinstance(m, dict):
            continue
        if m.get("error"):
            return str(m["error"])
        parts = []
        if "expected_odds" in m and "actual_odds" in m:
            parts.append(f"Odds: {_fmt_odds(m.get('expected_odds'))} → {_fmt_odds(m.get('actual_odds'))}")
        if "expected_handicap" in m and "actual_handicap" in m:
            parts.append(f"Hcap: {m.get('expected_handicap')} → {m.get('actual_handicap')}")
        if parts:
            return " | ".join(parts)
    return ""