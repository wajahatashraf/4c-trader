# telegram.py
# ─────────────────────────────────────────────────────────────
# All Telegram notification functions for PF bet placement
# ─────────────────────────────────────────────────────────────

import json
import requests

import timings
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, FAILED_BET_CHAT_ID


# ═══════════════════════════════════════════════════════════════
#  CORE SENDERS
# ═══════════════════════════════════════════════════════════════

def send_telegram_message(message):
    """Send a message to the main Telegram chat."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[PF] ⚠️ Telegram credentials not configured")
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"}

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("[PF] ✅ Telegram notification sent")
            return True
        print(f"[PF] ⚠️ Telegram API error: {response.status_code}")
        return False
    except Exception as e:
        print(f"[PF] ⚠️ Failed to send Telegram message: {e}")
        return False


def send_failed_bet_message(message):
    """Send a failed-bet notification to the dedicated chat."""
    if not TELEGRAM_BOT_TOKEN or not FAILED_BET_CHAT_ID:
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": FAILED_BET_CHAT_ID, "text": message, "parse_mode": "HTML"}

    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code == 200:
            print("[PF] ✅ Failed bet notification sent to dedicated chat")
            return True
        return False
    except Exception as e:
        print(f"[PF] ⚠️ Failed to send failed bet Telegram message: {e}")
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
#  ODDS FORMATTER
# ═══════════════════════════════════════════════════════════════

def _fmt_odds(odds):
    if odds is None:
        return ""
    try:
        v = float(odds)
        return f"+{int(v)}" if v > 0 else str(int(v))
    except Exception:
        return str(odds)


# ═══════════════════════════════════════════════════════════════
#  BET NOTIFICATION FORMATTERS
# ═══════════════════════════════════════════════════════════════

def _format_bet_description(game, bet_to_place):
    """Format bet description for PF games.

    game structure (PF parsed):
        {game_id, date, time, visitor: {name, rotation, spread, total, moneyline, ...},
         home: {name, rotation, spread, total, moneyline, ...}}
    """
    visitor = game.get("visitor", {})
    home = game.get("home", {})

    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "").lower()
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds"))
    handicap = bet_to_place.get("handicap", "")

    visitor_name = visitor.get("name", "")
    home_name = home.get("name", "")
    matchup = f"{visitor_name} @ {home_name}"
    match_id = game.get("game_id", "unknown")

    if bet_type == "SPREAD":
        bet_info = f"{team} {handicap} {odds} ${amount}"
    elif bet_type == "TOTAL":
        bet_info = f"{team} {handicap} {odds} ${amount}"
    elif bet_type == "MONEYLINE":
        bet_info = f"{team} {odds} ${amount}"
    else:
        bet_info = f"{team} {handicap} {odds} ${amount}" if handicap else f"{team} {odds} ${amount}"

    return bet_type, bet_info, matchup, match_id


def send_bet_success_notification(game, bet_to_place, time_taken=None,
                                  expected_vs_actual=None, is_aggregator_bet=False):
    """Send notification when bet is successfully placed."""
    bet_type, bet_info, matchup, match_id = _format_bet_description(game, bet_to_place)

    aggregator_tag = "🔆" if is_aggregator_bet else ""
    msg = f"🎯 <b>{aggregator_tag}PF BET PLACED</b>\n"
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

    breakdown = timings.summary()
    if breakdown:
        msg += f"\n📐 <code>{breakdown}</code>"

    wager_limit = bet_to_place.get("_wager_limit")
    if wager_limit is not None:
        placed_amount = bet_to_place.get("amount", 0)
        msg += f"\n⚠️ <b>Wager limit hit:</b> ${wager_limit:.0f} — placed ${placed_amount:.2f} instead"

    send_telegram_message(msg)


def send_bet_failure_notification(game, bet_to_place, error_details,
                                  expected_vs_actual=None, time_taken=None,
                                  is_aggregator_bet=False):
    """Send notification when bet fails."""
    if is_aggregator_bet:
        print("[PF] 🔆 Aggregator bet failed — skipping failure notification")
        return

    bet_type, bet_info, matchup, match_id = _format_bet_description(game, bet_to_place)
    amount = bet_to_place.get("amount", 0)

    msg = "❌ <b>PF BET FAILED</b>\n"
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

    error_msg = error_details.get("error", "") if isinstance(error_details, dict) else str(error_details)
    if error_msg:
        msg += f"\n\n🔁 <b>Error:</b> {str(error_msg)[:300]}"

    breakdown = timings.summary()
    if breakdown:
        msg += f"\n📐 <code>{breakdown}</code>"

    route_notification(msg, amount)


def send_no_game_notification(payload, mismatch_data, time_taken=None):
    """Send notification when game cannot be matched."""
    if payload.get("is_aggregator_bet", False):
        print("[PF] 🔆 Aggregator bet — no game found, skipping notification")
        return

    match_id = payload.get("match_id", "unknown")
    bet_to_place = payload.get("bet_to_place", {})
    bet_type = bet_to_place.get("type", "").upper()
    team = bet_to_place.get("team", "")
    amount = bet_to_place.get("amount", 0)
    odds = _fmt_odds(bet_to_place.get("odds") or bet_to_place.get("oddds", ""))
    handicap = bet_to_place.get("handicap", "")

    team_names = payload.get("team_names", "Unknown Teams")

    msg = f"⚠️ <b>PF NO MATCH FOUND</b>\n"
    msg += f"Match ID: {match_id}\n"
    msg += f"Game: {team_names}\n"
    msg += f"Bet Type: {bet_type}\n"
    msg += f"Bet: {team} {handicap} {odds} ${amount}"

    if time_taken is not None:
        msg += f"\n⏱️ Time: {time_taken:.2f}s"

    breakdown = timings.summary()
    if breakdown:
        msg += f"\n📐 <code>{breakdown}</code>"

    route_notification(msg, amount)
