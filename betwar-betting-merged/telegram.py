# telegram.py
# ─────────────────────────────────────────────────────────────
# All Telegram notification functions
# ─────────────────────────────────────────────────────────────

import json
import threading
import time

import requests
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, FAILED_BET_CHAT_ID


# ═══════════════════════════════════════════════════════════════
#  DEBOUNCE
# ═══════════════════════════════════════════════════════════════
#
# Some events (relogin success, upstream SERVER_500) can fire dozens of
# times per minute when something is wrong. We don't want to spam Telegram.
# `send_telegram_debounced(key, message, min_interval=900)` ensures that
# for a given `key`, at most one message is sent every `min_interval`
# seconds. Suppressed messages are counted and surfaced in the next
# allowed message so we don't silently lose visibility.

_DEBOUNCE_LOCK = threading.Lock()
_DEBOUNCE_LAST_SENT: dict = {}      # key -> last-send monotonic timestamp
_DEBOUNCE_SUPPRESSED: dict = {}     # key -> count of suppressed messages


def send_telegram_debounced(key: str, message: str, min_interval_seconds: int = 900):
    """Send a Telegram message, but at most once per `min_interval_seconds`
    for the given `key`. Returns True if the message was actually sent."""
    now = time.monotonic()
    with _DEBOUNCE_LOCK:
        last = _DEBOUNCE_LAST_SENT.get(key, 0.0)
        elapsed = now - last
        if last and elapsed < min_interval_seconds:
            _DEBOUNCE_SUPPRESSED[key] = _DEBOUNCE_SUPPRESSED.get(key, 0) + 1
            secs_left = int(min_interval_seconds - elapsed)
            print(f"🔇 Telegram debounced (key={key}, next in {secs_left}s, "
                  f"suppressed={_DEBOUNCE_SUPPRESSED[key]})")
            return False
        suppressed = _DEBOUNCE_SUPPRESSED.pop(key, 0)
        _DEBOUNCE_LAST_SENT[key] = now

    if suppressed:
        message = f"{message}\n\n(🔇 {suppressed} similar message(s) suppressed in the last {min_interval_seconds // 60} min)"
    return send_telegram_message(message)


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
    """Get (visitor_name, home_name) from a game object."""
    sides = game.get("sides", [])
    if not sides:
        return "", ""
    visitor = min(sides, key=lambda x: int(x.get("rotation", 0)))
    home = max(sides, key=lambda x: int(x.get("rotation", 0)))
    return visitor.get("name", ""), home.get("name", "")


def _format_bet_description(game, bet_to_place):
    """Format bet description with only relevant data per bet type."""
    sides = game["sides"]
    visitor = min(sides, key=lambda x: int(x["rotation"]))
    home = max(sides, key=lambda x: int(x["rotation"]))

    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "").lower()
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds"))
    handicap = bet_to_place.get("handicap", "")

    visitor_name = visitor.get("name", "")
    home_name = home.get("name", "")
    matchup = f"{visitor_name} @ {home_name}"
    match_id = game.get("matchId", "unknown")

    if bet_type == "SPREAD":
        team_label = "visitor" if team == "visitor" else "home"
        bet_info = f"{team_label} {handicap} {odds} ${amount}"
    elif bet_type == "TOTAL":
        team_label = team  # "over" or "under"
        bet_info = f"{team_label} {handicap} {odds} ${amount}"
    elif bet_type == "MONEYLINE":
        team_label = "visitor" if team == "visitor" else "home"
        bet_info = f"{team_label} {odds} ${amount}"
    else:
        bet_info = f"{team} {handicap} {odds} ${amount}" if handicap else f"{team} {odds} ${amount}"

    return bet_type, bet_info, matchup, match_id


def send_bet_success_notification(game, bet_to_place, response_data,
                                  expected_vs_actual=None, time_taken=None,
                                  is_aggregator_bet=False):
    """Send notification when bet is successfully placed."""
    bet_type, bet_info, matchup, match_id = _format_bet_description(game, bet_to_place)

    aggregator_tag = "🔆" if is_aggregator_bet else ""
    msg = f"🎯 <b>{aggregator_tag}BET PLACED (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {matchup}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {bet_info}\n"

    if expected_vs_actual:
        msg += (
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}\n"
        )

    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s"

    # If bet was reduced due to wager limit, show that info
    wager_limit = bet_to_place.get("_wager_limit")
    if wager_limit is not None:
        placed_amount = bet_to_place.get("amount", 0)
        msg += f"\n⚠️ <b>Wager limit hit:</b> ${wager_limit:.0f} — placed ${placed_amount:.2f} instead"

    # Add balance info if available
    if "balance" in response_data:
        balance = response_data.get("balance", {})
        if isinstance(balance, dict):
            current_balance = balance.get("current", "N/A")
            msg += f"\n💰 Balance: ${current_balance}"

    send_telegram_message(msg)


def send_bet_failure_notification(game, bet_to_place, error_details,
                                  expected_vs_actual=None, time_taken=None,
                                  is_aggregator_bet=False):
    """Send notification when bet fails.
    - Aggregator bets: NO failure notification.
    - Amount > 500: send to FAILED_BET_CHAT_ID only.
    - Amount <= 500: send to TELEGRAM_CHAT_ID only.
    """
    if is_aggregator_bet:
        print("🔆 Aggregator bet failed — skipping failure notification")
        return

    bet_type, bet_info, matchup, match_id = _format_bet_description(game, bet_to_place)
    amount = bet_to_place.get("amount", 0)

    msg = "❌ <b>BET FAILED - MISMATCH (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {matchup}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {bet_info}\n"

    if time_taken is not None:
        msg += f"⏱️ Time: {time_taken:.2f}s\n"

    if expected_vs_actual:
        msg += (
            f"\n📊 <b>Mismatch:</b>\n"
            f"Old Handicap: {expected_vs_actual.get('expected_handicap')} | "
            f"Old Odds: {_fmt_odds(expected_vs_actual.get('expected_odds'))} | "
            f"New Handicap: {expected_vs_actual.get('actual_handicap')} | "
            f"New Odds: {_fmt_odds(expected_vs_actual.get('actual_odds'))}"
        )

    # Append API response if available
    api_response = error_details.get("response") if isinstance(error_details, dict) else None
    if api_response:
        msg += "\n\n🔁 <b>API Response:</b>\n"
        try:
            msg += json.dumps(api_response, indent=2)
        except Exception:
            msg += str(api_response)

    route_notification(msg, amount)


def send_no_game_notification(payload, mismatch_data, time_taken=None):
    """Send notification when game cannot be matched.
    - Aggregator bets: NO notification.
    - Amount > 500: send to FAILED_BET_CHAT_ID only.
    - Amount <= 500: send to TELEGRAM_CHAT_ID only.
    """
    if payload.get("is_aggregator_bet", False):
        print("🔆 Aggregator bet — no game found, skipping notification")
        return

    match_id = payload.get("match_id", "unknown")
    bet_to_place = payload.get("bet_to_place", {})
    rotation = payload.get("rotation") or bet_to_place.get("rotation")

    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds") or bet_to_place.get("oddds", ""))
    handicap = bet_to_place.get("handicap", "")

    team_names = payload.get("team_names", "Unknown Teams")
    if not team_names or team_names == "Unknown Teams":
        if mismatch_data and len(mismatch_data) > 0:
            first_match = mismatch_data[0]
            if "teams" in first_match:
                team_names = " @ ".join(first_match["teams"])

    msg = f"⚠️ <b>NO MATCH FOUND (Betwar)</b>\n"
    msg += f"Match ID: {match_id}\n"
    if rotation is not None:
        msg += f"Rotation: {rotation}\n"
    msg += f"Game: {team_names}\n"

    if bet_type == "SPREAD":
        msg += f"Bet Type: SPREAD\n"
        msg += f"Bet: {team} {handicap} {odds} ${amount}"
    elif bet_type == "TOTAL":
        msg += f"Bet Type: TOTAL\n"
        msg += f"Bet: {team} {handicap} {odds} ${amount}"
    elif bet_type == "MONEYLINE":
        msg += f"Bet Type: MONEYLINE\n"
        msg += f"Bet: {team} {odds} ${amount}"
    else:
        msg += f"Bet Type: {bet_type}\n"
        msg += f"Bet: {team}"
        if handicap:
            msg += f" {handicap}"
        msg += f" {odds} ${amount}"

    if time_taken is not None:
        msg += f"\n⏱️ Time: {time_taken:.2f}s"

    route_notification(msg, amount)
