# session.py
# ─────────────────────────────────────────────────────────────
# Driver lifecycle management, relogin, zombie cleanup, shared state
# ─────────────────────────────────────────────────────────────

import subprocess
import threading
import time
from datetime import datetime
import pytz
from browser import create_driver
from telegram import send_telegram_message

_CENTRAL = pytz.timezone("America/Chicago")


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE  (imported by other modules)
# ═══════════════════════════════════════════════════════════════

driver = None
current_token = None
lock = threading.Lock()
relogin_lock = threading.Lock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []

# ── Pending bet queue (used when Chrome is down) ──
pending_bets = []          # list of payload dicts
pending_bets_lock = threading.Lock()


# ═══════════════════════════════════════════════════════════════
#  ZOMBIE CLEANUP
# ═══════════════════════════════════════════════════════════════

def kill_zombie_chromes():
    """Force-kill leftover Chrome processes not cleaned up by driver.quit()."""
    try:
        result = subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        if result.returncode == 0:
            print("🔪 Killed leftover Chrome processes")
        time.sleep(1)
    except Exception as e:
        print(f"⚠️ pkill chrome failed: {e}")


# ═══════════════════════════════════════════════════════════════
#  DRIVER LIFECYCLE
# ═══════════════════════════════════════════════════════════════

def queue_bet(payload: dict):
    """Add a bet payload to the pending queue for processing once Chrome recovers."""
    with pending_bets_lock:
        pending_bets.append(payload)
    print(f"📥 Bet queued (queue size: {len(pending_bets)}): tx_id={payload.get('tx_id')}")


def _drain_pending_bets():
    """
    Process all queued bets after Chrome recovers.
    Runs in a background thread so it doesn't block the relogin caller.
    """
    import time as _time
    from bet_placer import place_bet
    from game_matcher import match_game_with_retry
    from main import _extract_tx_ids, _record_tx_ids

    with pending_bets_lock:
        bets_to_process = list(pending_bets)
        pending_bets.clear()

    if not bets_to_process:
        return

    print(f"🔄 Draining {len(bets_to_process)} queued bet(s)...")
    for payload in bets_to_process:
        # Same id-set logic as the immediate path: span both the singular tx_id
        # (1x2) and the tx_ids array (legacy 2-way packaged fills).
        tx_ids = _extract_tx_ids(payload)
        tx_id = tx_ids[0] if tx_ids else None
        # Any-overlap = duplicate: if ANY id was already processed, skip.
        if any(t in already_processed_txids for t in tx_ids):
            print(f"⏭️ Queued bet tx_id={tx_id} already processed, skipping")
            continue
        try:
            print(f"🎯 Processing queued bet tx_id={tx_id}")
            start_time = _time.time()
            game, mismatch, attempts_made = match_game_with_retry(payload)
            if not game:
                print(f"❌ Queued bet tx_id={tx_id}: no matching game found")
                continue
            is_aggregator = payload.get("is_aggregator_bet", False)
            result = place_bet(game, payload["bet_to_place"], start_time=start_time,
                               is_aggregator_bet=is_aggregator, retries_attempted=attempts_made)
            if result.get("success") and tx_ids:
                _record_tx_ids(tx_ids)
            print(f"{'✅' if result.get('success') else '❌'} Queued bet tx_id={tx_id}: {result.get('success')}")
        except Exception as e:
            print(f"❌ Queued bet tx_id={tx_id} failed: {e}")


def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver + token."""
    global driver, current_token

    is_relogin = driver is not None  # True if replacing an existing session

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver, current_token = create_driver(headless=True, max_retries=10)
    print("✅ Logged in — driver is live (ParadiseWager)")

    try:
        now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
        label = "✅ <b>Re-Login</b>" if is_relogin else "✅ <b>Login</b>"
        send_telegram_message(
            f"{label} <b>(PW)</b>\n"
            f"🕐 Time: {now_str}\n"
            f"✅ Session started successfully."
        )
    except Exception as e:
        print(f"⚠️ Login Telegram notification failed: {e}")

    # Process any bets that arrived while Chrome was down
    if pending_bets:
        threading.Thread(target=_drain_pending_bets, daemon=True).start()


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — skips if another thread already refreshed."""
    global relogin_in_progress
    with relogin_lock:
        if dead_driver is not None and driver is not dead_driver:
            print("⏭️ Relogin skipped — another thread already refreshed")
            return
        relogin_in_progress = True
        try:
            create_new_driver()
        finally:
            relogin_in_progress = False


def relogin():
    """Trigger a relogin from any module."""
    global driver, current_token
    print("🔄 Relogin triggered (ParadiseWager)")
    current_token = None
    dead = driver
    _safe_relogin(dead_driver=dead)