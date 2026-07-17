# session.py
# ─────────────────────────────────────────────────────────────
# Driver lifecycle management, relogin, zombie cleanup, shared state
# ─────────────────────────────────────────────────────────────

import subprocess
import threading
import time
from datetime import datetime

import pytz

from browser import create_driver, extract_jwt_from_network_logs, log_token_claims
from config import LOGIN_URL, USERNAME, PASSWORD
from telegram import send_telegram_message

_CENTRAL = pytz.timezone("America/Chicago")


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE  (imported by other modules)
# ═══════════════════════════════════════════════════════════════

driver = None
current_token = None
wgbs_value = None
lock = threading.Lock()
relogin_lock = threading.Lock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []

# Set to True by any caller that observes a write-side auth failure that
# the read-side GetSportOffering probe can't detect — e.g. bone.ag returning
# Code 5 "Another user has taken over your session" on ProcessTicket. The
# background health check (monitors.session_health_check_loop) consults this
# flag and forces an immediate relogin without waiting for its own probe to
# notice. Reset to False at the end of _safe_relogin's finally.
session_dead = False
session_dead_reason = ""

# ── Pending bet queue (used when Chrome is down) ──
pending_bets = []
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
    """Process all queued bets after Chrome recovers."""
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
                               is_aggregator_bet=is_aggregator)
            if result.get("success") and tx_ids:
                _record_tx_ids(tx_ids)
            print(f"{'✅' if result.get('success') else '❌'} Queued bet tx_id={tx_id}: {result.get('success')}")
        except Exception as e:
            print(f"❌ Queued bet tx_id={tx_id} failed: {e}")


def _driver_is_alive(d) -> bool:
    """Cheap liveness check that doesn't require a network roundtrip."""
    if d is None:
        return False
    try:
        sid = getattr(d, "session_id", None)
        if not sid:
            return False
        _ = d.current_url
        return True
    except Exception:
        return False


def soft_relogin():
    """Re-login WITHOUT spawning a new Chrome process.

    Cost: ~2-3s (page nav + form fill + JWT extract), vs. ~10s for a full
    create_new_driver() (which adds Chrome quit + zombie pkill + Chrome
    respawn + initial nav). Used by _safe_relogin as the happy-path
    recovery; the full path stays as a fallback when the driver itself is
    dead or login form isn't reachable.

    Returns the new token on success. Raises RuntimeError on failure so the
    caller can fall back to create_new_driver.
    """
    global driver, current_token

    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    t0 = time.time()
    if not _driver_is_alive(driver):
        raise RuntimeError("soft_relogin: driver not alive — needs full restart")

    print("🪶 Soft relogin: navigating existing driver to LOGIN_URL...")
    try:
        try:
            driver.get_log("performance")
        except Exception:
            pass

        driver.get(LOGIN_URL)

        wait = WebDriverWait(driver, 20)
        username_input = wait.until(
            EC.visibility_of_element_located((By.ID, "customerId"))
        )
        username_input.clear()
        username_input.send_keys(USERNAME)

        password_input = driver.find_element(By.ID, "password")
        password_input.clear()
        password_input.send_keys(PASSWORD)

        submit_btn = driver.find_element(By.ID, "submitBtn")
        driver.execute_script("arguments[0].click();", submit_btn)
        time.sleep(1.5)

        token = extract_jwt_from_network_logs(driver)
        if not token:
            raise RuntimeError("soft_relogin: JWT not found in performance logs after re-submit")

        current_token = token
        dur = time.time() - t0
        print(f"✅ Soft relogin succeeded in {dur:.2f}s — token refreshed: {token[:30]}...")
        log_token_claims(token, where="soft-relogin")

        try:
            now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
            send_telegram_message(
                f"✅ <b>Re-Login (soft)</b> <b>(Bone)</b>\n"
                f"🕐 Time: {now_str}\n"
                f"⚡ Recovery: {dur:.2f}s (reused Chrome)"
            )
        except Exception as e:
            print(f"⚠️ Soft re-login Telegram notification failed: {e}")

        return token

    except Exception as e:
        dur = time.time() - t0
        raise RuntimeError(f"soft_relogin failed after {dur:.2f}s: {e}")


def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver + token."""
    global driver, current_token, wgbs_value

    is_relogin = driver is not None

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver, current_token = create_driver(headless=True, max_retries=10)
    print("✅ Logged in — driver is live (Bone)")
    # if wgbs_value is not None:
    #     print(f"🔑 wGBS stored in session: {wgbs_value}")
    # else:
    #     print("⚠️ wGBS not available — bets will omit this field")

    try:
        now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
        label = "✅ <b>Re-Login</b>" if is_relogin else "✅ <b>Login</b>"
        send_telegram_message(
            f"{label} <b>(Bone)</b>\n"
            f"🕐 Time: {now_str}\n"
            f"✅ Session started successfully."
        )
    except Exception as e:
        print(f"⚠️ Login Telegram notification failed: {e}")

    if pending_bets:
        threading.Thread(target=_drain_pending_bets, daemon=True).start()


# Track consecutive soft_relogin failures so we stop trying the fast path
# once it's clearly broken (e.g. login form changed, JWT extract is failing
# for some non-transient reason). Reset whenever soft_relogin succeeds.
_soft_relogin_consecutive_failures = 0
_SOFT_RELOGIN_FAILURE_THRESHOLD = 2


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — tries the cheap soft path first, falls back to
    a full create_new_driver if soft fails (or has failed twice in a row).

    Skips entirely if another thread already refreshed the driver.
    """
    global relogin_in_progress, session_dead, session_dead_reason
    global _soft_relogin_consecutive_failures
    with relogin_lock:
        if dead_driver is not None and driver is not dead_driver:
            print("⏭️ Relogin skipped — another thread already refreshed")
            return
        relogin_in_progress = True
        try:
            tried_soft = False
            soft_ok = False
            if (
                _driver_is_alive(driver)
                and _soft_relogin_consecutive_failures < _SOFT_RELOGIN_FAILURE_THRESHOLD
            ):
                tried_soft = True
                try:
                    soft_relogin()
                    _soft_relogin_consecutive_failures = 0
                    soft_ok = True
                except Exception as soft_err:
                    _soft_relogin_consecutive_failures += 1
                    print(
                        f"⚠️ Soft relogin failed "
                        f"({_soft_relogin_consecutive_failures}/"
                        f"{_SOFT_RELOGIN_FAILURE_THRESHOLD}): {soft_err}"
                    )

            if not soft_ok:
                if tried_soft:
                    print("⏬ Falling back to full create_new_driver()")
                create_new_driver()
                _soft_relogin_consecutive_failures = 0
        finally:
            relogin_in_progress = False
            session_dead = False
            session_dead_reason = ""


def relogin():
    """Trigger a relogin from any module."""
    global driver, current_token
    print("🔄 Relogin triggered (Bone)")
    current_token = None
    dead = driver
    _safe_relogin(dead_driver=dead)