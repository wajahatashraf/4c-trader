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
# Epoch of the last successful (soft or hard) login. The health loop uses it
# for the age-based proactive relogin: write-side kicks correlate with session
# age (>17 min ≈ 85% kick on first AddToWager), and a fresh login always wins.
last_login_time = None
lock = threading.Lock()
relogin_lock = threading.Lock()
# Serializes the AddToWager -> ProcessTicket pair. `lock` above only guards a
# single API call, which is not enough: AddToWager registers a line in the
# book's server-side wager slip and ProcessTicket then submits, so two bets
# interleaving between those two calls share slip state. Re-entrant because the
# retry helpers (_relogin_and_retry & co.) re-enter place_bet on the same
# thread, and the max-wager cascade nests place_bet inside place_bet.
#
# Concurrency here is real, not hypothetical: _drain_pending_bets() replays
# queued bets from a background thread while a live request can be mid-flight.
# The seeder has only ever sent football-free, sequential traffic (the 9-bet
# burst on 2026-08-09 was ~5s apart), so this has not bitten yet — a full NFL
# slate is the first time many games move at once.
wager_lock = threading.RLock()
relogin_in_progress = False
bet_in_progress = False
already_processed_txids = []

# Set to True by any caller that observes a write-side auth failure that the
# read-side GetSportOffering probe can't detect (e.g. betamapola returning a
# takeover / SessionExpired on a write endpoint). The background health check
# (monitors.session_health_check_loop) consults this flag to force an immediate
# relogin. Reset to False in _safe_relogin's finally. Now live (Phase 1b ported):
# bet_placer._mark_session_dead_if_takeover sets it, and the health loop also
# runs a write-gated probe (Betting.asmx/GetOpenWagers) to catch takeovers
# before a bet does.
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

    Cost: ~1.5-2.5s (page nav + form fill + JWT poll), vs. ~10s for a full
    create_new_driver() (which adds Chrome quit + zombie pkill + Chrome respawn
    + initial nav). Used by _safe_relogin as the happy-path recovery; the full
    path stays as a fallback when the driver is dead or the login form isn't
    reachable.

    Mirrors create_driver()'s betamapola login (form ids: account / password /
    LogInAccount) but reuses the live Chrome. Returns the new token on success;
    raises RuntimeError on failure so the caller can fall back to full.
    """
    global driver, current_token, last_login_time

    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    t0 = time.time()
    if not _driver_is_alive(driver):
        raise RuntimeError("soft_relogin: driver not alive — needs full restart")

    print("🪶 Soft relogin: navigating existing driver to LOGIN_URL...")
    try:
        # Drain stale performance logs so extract_jwt sees only the fresh login.
        try:
            driver.get_log("performance")
        except Exception:
            pass

        driver.get(LOGIN_URL)

        # No fixed sleep here — the WebDriverWait below already polls for the
        # login form to render.
        wait = WebDriverWait(driver, 20)
        username_input = wait.until(
            EC.visibility_of_element_located((By.ID, "account"))
        )
        username_input.clear()
        username_input.send_keys(USERNAME)

        password_input = driver.find_element(By.ID, "password")
        password_input.clear()
        password_input.send_keys(PASSWORD)

        # Tokens that predate this login attempt. Polling starts immediately
        # after the click, and extract_jwt's cookie fallback can surface the
        # OLD session's JWT before the fresh login response lands — anything
        # in this set is rejected below.
        stale_tokens = {current_token} if current_token else set()
        try:
            for c in driver.get_cookies():
                v = str(c.get("value", ""))
                if "eyJ" in v:
                    stale_tokens.add(v)
        except Exception:
            pass

        # Second drain right before submit so the poll only ever sees
        # post-click traffic (page-load requests could carry the old token).
        try:
            driver.get_log("performance")
        except Exception:
            pass

        submit_btn = driver.find_element(By.ID, "LogInAccount")
        driver.execute_script("arguments[0].click();", submit_btn)

        # Poll for the fresh JWT instead of a fixed 1.5s sleep — the login
        # response usually lands well under a second after the click, and the
        # longer deadline also rides out a slow response that the old fixed
        # sleep would have missed (forcing a ~10s full driver rebuild).
        token = None
        deadline = time.time() + 6
        while time.time() < deadline:
            candidate = extract_jwt_from_network_logs(driver)
            if candidate and candidate not in stale_tokens:
                token = candidate
                break
            time.sleep(0.15)
        if not token:
            raise RuntimeError("soft_relogin: fresh JWT not seen within 6s of submit")

        current_token = token
        last_login_time = time.time()
        dur = time.time() - t0
        print(f"✅ Soft relogin succeeded in {dur:.2f}s — token refreshed: {token[:30]}...")
        log_token_claims(token, where="soft-relogin")

        # No Telegram notification here — a successful soft relogin is routine
        # and the chat notice was just noise. Failures still surface via the
        # hard-relogin path below.

        return token

    except Exception as e:
        dur = time.time() - t0
        raise RuntimeError(f"soft_relogin failed after {dur:.2f}s: {e}")


def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver + token."""
    global driver, current_token, wgbs_value, last_login_time

    is_relogin = driver is not None

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver, current_token = create_driver(headless=True, max_retries=10)
    last_login_time = time.time()
    print("✅ Logged in — driver is live (Amapola)")
    # if wgbs_value is not None:
    #     print(f"🔑 wGBS stored in session: {wgbs_value}")
    # else:
    #     print("⚠️ wGBS not available — bets will omit this field")

    try:
        now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
        label = "✅ <b>Re-Login</b>" if is_relogin else "✅ <b>Login</b>"
        send_telegram_message(
            f"{label} <b>(AM)</b>\n"
            f"🕐 Time: {now_str}\n"
            f"✅ Session started successfully."
        )
    except Exception as e:
        print(f"⚠️ Login Telegram notification failed: {e}")

    if pending_bets:
        threading.Thread(target=_drain_pending_bets, daemon=True).start()


# Track consecutive soft_relogin failures so we stop trying the fast path once
# it's clearly broken (e.g. login form changed, JWT extract failing for a
# non-transient reason). Reset whenever soft_relogin succeeds.
_soft_relogin_consecutive_failures = 0
_SOFT_RELOGIN_FAILURE_THRESHOLD = 2


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — tries the cheap soft path first, falls back to a
    full create_new_driver if soft fails (or has failed twice in a row).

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
            elif pending_bets:
                # Bets that arrived during THIS soft relogin got queued by
                # main.py (relogin_in_progress was set). create_new_driver
                # drains its own queue; the soft path must too, or a bet
                # queued in the 2-5s window sits until the next hard relogin.
                threading.Thread(target=_drain_pending_bets, daemon=True).start()
        finally:
            relogin_in_progress = False
            session_dead = False
            session_dead_reason = ""


def relogin():
    """Trigger a relogin from any module."""
    global driver, current_token
    print("🔄 Relogin triggered (Amapola)")
    current_token = None
    dead = driver
    _safe_relogin(dead_driver=dead)