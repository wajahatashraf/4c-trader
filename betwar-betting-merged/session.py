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
from telegram import send_telegram_message, send_telegram_debounced

_CENTRAL = pytz.timezone("America/Chicago")


# ═══════════════════════════════════════════════════════════════
#  SHARED STATE  (imported by other modules)
# ═══════════════════════════════════════════════════════════════

driver = None
current_token = None
lock = threading.Lock()
relogin_lock = threading.Lock()
bet_lock = threading.Lock()          # serializes entire bet flow (match + place) one-by-one
relogin_in_progress = False
relogin_done_event = threading.Event()   # threads wait on this during relogin
bet_in_progress = False
already_processed_txids = []

# Monotonic counter — incremented every time a new driver is created.
# Threads capture this BEFORE making an API call, then pass it to relogin().
# If the generation has already advanced, the relogin is skipped.
_driver_generation = 0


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

def get_driver_generation():
    """Return current driver generation.
    Callers capture this BEFORE an API call, then pass it to relogin()
    so we can tell if the driver was already replaced by another thread."""
    return _driver_generation


def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver."""
    global driver, current_token, _driver_generation

    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass
        driver = None

    kill_zombie_chromes()
    driver = create_driver(headless=True, max_retries=10)
    _driver_generation += 1
    print(f"✅ Logged in successfully — browser driver is live (generation {_driver_generation})")

    # Notify on first login always; debounce re-login spam to once / 15 min.
    try:
        now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
        if _driver_generation == 1:
            send_telegram_message(
                f"✅ Login <b>(Betwar)</b>\n"
                f"🕐 Time: {now_str}\n"
                f"✅ Session started successfully."
            )
        else:
            send_telegram_debounced(
                key="betwar_relogin",
                message=(
                    f"✅ Re-Login <b>(Betwar)</b>\n"
                    f"🕐 Time: {now_str}\n"
                    f"✅ Session refreshed (generation {_driver_generation})."
                ),
                min_interval_seconds=900,
            )
    except Exception as e:
        print(f"⚠️ Failed to send login Telegram notification: {e}")


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — used ONLY by health check (no generation info).
    Skips if another thread already refreshed the driver reference."""
    global relogin_in_progress, current_token

    with relogin_lock:
        if dead_driver is not None and driver is not dead_driver:
            print("⏭️ Relogin skipped — another thread already refreshed the session")
            return

        if relogin_in_progress:
            print("⏳ Relogin in progress by another thread — waiting...")
            is_owner = False
        else:
            relogin_in_progress = True
            relogin_done_event.clear()
            current_token = None
            is_owner = True

    if not is_owner:
        relogin_done_event.wait(timeout=30)
        print(f"✅ Relogin wait complete — driver is now gen {_driver_generation}")
        return

    try:
        print("🔄 Relogin triggered (health check) — closing old driver and starting fresh")
        create_new_driver()
    finally:
        with relogin_lock:
            relogin_in_progress = False
            relogin_done_event.set()


def relogin(failed_generation=None):
    """Quit the current driver and create a fresh logged-in driver.

    Args:
        failed_generation: The driver generation the caller was using when
            the error happened.  If the generation has already moved on,
            this call is a no-op (another thread already fixed it).

    Behavior:
        - First thread in:  acquires lock, creates new driver, wakes waiters.
        - Other threads:    see relogin_in_progress, wait up to 30s, then
          return with the fresh driver ready to use.
    """
    global relogin_in_progress, current_token

    with relogin_lock:
        # ── Check 1: driver already replaced by another thread? ──
        if failed_generation is not None and _driver_generation != failed_generation:
            print(f"⏭️ Relogin skipped — driver already replaced "
                  f"(was gen {failed_generation}, now gen {_driver_generation})")
            return

        # ── Check 2: another thread already doing the relogin? ──
        if relogin_in_progress:
            print("⏳ Relogin in progress by another thread — waiting for it to finish...")
            is_owner = False
        else:
            # We are the first thread — take ownership
            relogin_in_progress = True
            relogin_done_event.clear()
            current_token = None
            is_owner = True

    if not is_owner:
        # Wait for the owning thread to finish (up to 30s)
        relogin_done_event.wait(timeout=30)
        print(f"✅ Relogin wait complete — driver is now gen {_driver_generation}")
        return

    # We own the relogin — do the actual work
    try:
        print("🔄 Relogin triggered — closing old driver and starting fresh")
        create_new_driver()
    finally:
        with relogin_lock:
            relogin_in_progress = False
            relogin_done_event.set()  # wake up ALL waiting threads