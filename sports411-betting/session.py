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
lock = threading.Lock()
relogin_lock = threading.Lock()
bet_lock = threading.Lock()          # serializes entire bet flow one-by-one
relogin_in_progress = False
relogin_done_event = threading.Event()
bet_in_progress = False
already_processed_txids = []
extracted_user_id = None             # set by browser.py after login

# Monotonic counter — incremented every time a new driver is created.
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
    return _driver_generation


def create_new_driver():
    """Quit old driver, kill zombies, create fresh driver."""
    global driver, _driver_generation

    is_relogin = driver is not None  # True if replacing an existing session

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

    try:
        now_str = datetime.now(_CENTRAL).strftime("%Y-%m-%d %H:%M %Z")
        label = "✅ <b>Re-Login</b>" if is_relogin else "✅ <b>Login</b>"
        send_telegram_message(
            f"{label} <b>(S411)</b>\n"
            f"🕐 Time: {now_str}\n"
            f"✅ Session started successfully."
        )
    except Exception as e:
        print(f"⚠️ Login Telegram notification failed: {e}")


def _safe_relogin(dead_driver=None):
    """Thread-safe relogin — used ONLY by health check."""
    global relogin_in_progress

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
    """Quit the current driver and create a fresh logged-in driver."""
    global relogin_in_progress

    with relogin_lock:
        if failed_generation is not None and _driver_generation != failed_generation:
            print(f"⏭️ Relogin skipped — driver already replaced "
                  f"(was gen {failed_generation}, now gen {_driver_generation})")
            return

        if relogin_in_progress:
            print("⏳ Relogin in progress by another thread — waiting for it to finish...")
            is_owner = False
        else:
            relogin_in_progress = True
            relogin_done_event.clear()
            is_owner = True

    if not is_owner:
        relogin_done_event.wait(timeout=30)
        print(f"✅ Relogin wait complete — driver is now gen {_driver_generation}")
        return

    try:
        print("🔄 Relogin triggered — closing old driver and starting fresh")
        create_new_driver()
    finally:
        with relogin_lock:
            relogin_in_progress = False
            relogin_done_event.set()
